import ipaddress
import socket
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urljoin, urlparse

import cloudscraper
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

app = FastAPI(title="Public Cloudscraper API", version="1.0.0")

TIMEOUT = 25
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
RATE_LIMIT = 600  # requests per client IP per minute; supports image batches from manga engines
rate_hits = defaultdict(deque)
rate_lock = threading.Lock()
request_slots = threading.BoundedSemaphore(30)

BLOCKED_HEADERS = {
    "host", "content-length", "connection", "transfer-encoding",
    "proxy-authorization", "proxy-connection", "keep-alive", "upgrade",
}

class FetchRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=4096)
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    data: str | None = None

def validate_target(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(400, "Only valid HTTP/HTTPS URLs are allowed")
    if parsed.username or parsed.password:
        raise HTTPException(400, "Credentials in URLs are not allowed")
    if parsed.port not in (None, 80, 443):
        raise HTTPException(400, "Only ports 80 and 443 are allowed")
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise HTTPException(403, "Local network targets are blocked")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))}
    except socket.gaierror:
        raise HTTPException(400, "Unable to resolve target host")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise HTTPException(403, "Private, local, and reserved network targets are blocked")

def check_rate_limit(ip: str) -> None:
    now = time.monotonic()
    with rate_lock:
        hits = rate_hits[ip]
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= RATE_LIMIT:
            raise HTTPException(429, "Rate limit exceeded: 30 requests per minute")
        hits.append(now)

def fetch_upstream(url: str, method: str, headers: dict[str, str], data: str | None):
    validate_target(url)
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    safe_headers = {
        k: v for k, v in headers.items()
        if k.lower() not in BLOCKED_HEADERS and "\r" not in v and "\n" not in v
    }
    current_url = url
    for redirect_count in range(MAX_REDIRECTS + 1):
        validate_target(current_url)
        upstream = scraper.request(
            method, current_url, headers=safe_headers,
            data=data if method == "POST" else None,
            timeout=TIMEOUT, allow_redirects=False, stream=True,
        )
        if upstream.is_redirect or upstream.is_permanent_redirect:
            location = upstream.headers.get("Location")
            upstream.close()
            if not location or redirect_count >= MAX_REDIRECTS:
                raise HTTPException(502, "Too many or invalid redirects")
            current_url = urljoin(current_url, location)
            continue
        chunks, total = [], 0
        for chunk in upstream.iter_content(64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                upstream.close()
                raise HTTPException(413, "Upstream response exceeds 20 MB limit")
            chunks.append(chunk)
        body = b"".join(chunks)
        status = upstream.status_code
        content_type = upstream.headers.get("Content-Type", "application/octet-stream")
        output_headers = {}
        for name in ("Content-Disposition", "Cache-Control", "Last-Modified", "ETag"):
            if name in upstream.headers:
                output_headers[name] = upstream.headers[name]
        upstream.close()
        return status, content_type, output_headers, body, current_url
    raise HTTPException(502, "Unable to follow upstream redirects")

@app.get("/health")
def health():
    return {"ok": True, "service": "public-cloudscraper-api", "version": "1.0.0"}

@app.get("/fetch")
def fetch_get(request: Request, url: str):
    check_rate_limit(request.client.host if request.client else "unknown")
    if not request_slots.acquire(blocking=False):
        raise HTTPException(503, "Server is busy; retry shortly")
    try:
        status, content_type, headers, body, final_url = fetch_upstream(url, "GET", {}, None)
        headers["X-Upstream-URL"] = final_url
        return Response(content=body, status_code=status, media_type=content_type, headers=headers)
    finally:
        request_slots.release()

@app.post("/fetch")
def fetch_post(payload: FetchRequest, request: Request):
    check_rate_limit(request.client.host if request.client else "unknown")
    method = payload.method.upper()
    if method not in ("GET", "POST"):
        raise HTTPException(405, "Only GET and POST methods are supported")
    if payload.data and len(payload.data.encode("utf-8")) > MAX_REQUEST_BYTES:
        raise HTTPException(413, "Request body exceeds 2 MB limit")
    if not request_slots.acquire(blocking=False):
        raise HTTPException(503, "Server is busy; retry shortly")
    try:
        status, content_type, headers, body, final_url = fetch_upstream(
            payload.url, method, payload.headers, payload.data
        )
        headers["X-Upstream-URL"] = final_url
        return Response(content=body, status_code=status, media_type=content_type, headers=headers)
    finally:
        request_slots.release()
