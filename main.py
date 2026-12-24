import os
import re
import threading
from urllib.parse import urljoin, urlparse, urlencode, parse_qs, urlunparse

import cloudscraper
from bs4 import BeautifulSoup
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

BASE = "https://fareeqx.com"
TOKEN = os.getenv("API_TOKEN", "").strip()
_tls = threading.local()
app = FastAPI(title="FareeqX Python API", version="1.0.0",
              description="FareeqX scraper using cloudscraper. Original image URLs only; no image processing or storage.")

def session():
    s = getattr(_tls, "scraper", None)
    if s is None:
        s = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "mobile": False})
        s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "ar,en-US;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": BASE + "/"
        })
        _tls.scraper = s
    return s

def safe_url(raw):
    raw = (raw or "").strip().strip("\"'")
    if not raw:
        raise HTTPException(400, "URL is required")
    if raw.startswith("/"):
        raw = urljoin(BASE, raw)
    elif not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    p = urlparse(raw)
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or not (host == "fareeqx.com" or host.endswith(".fareeqx.com")):
        raise HTTPException(400, "URL must belong to fareeqx.com")
    if p.username or p.password:
        raise HTTPException(400, "URL credentials are not allowed")
    return raw

def html(raw):
    url = safe_url(raw)
    try:
        r = session().get(url, timeout=(12, 25), allow_redirects=True)
        r.raise_for_status()
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        raise HTTPException(502, f"FareeqX request failed: HTTP {status}" if status else f"FareeqX request failed: {e}")
    final = safe_url(r.url)
    if "html" not in r.headers.get("content-type", "text/html").lower():
        raise HTTPException(502, "FareeqX response is not HTML")
    if len(r.content) > 5 * 1024 * 1024:
        raise HTTPException(502, "FareeqX HTML exceeds 5 MB")
    r.encoding = r.encoding or r.apparent_encoding
    return r.text, final

def soup(text):
    return BeautifulSoup(text, "html.parser")

def txt(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""

def absolute(raw, base):
    if not raw or raw.strip().startswith(("data:", "blob:", "javascript:")):
        return None
    value = urljoin(base, raw.strip())
    return value if urlparse(value).scheme in ("http", "https") else None

def series_slug(url):
    parts = [x for x in urlparse(url).path.split("/") if x]
    try:
        i = next(i for i, x in enumerate(parts) if x.lower() == "series")
        return parts[i+1] if len(parts) == i+2 else None
    except (StopIteration, IndexError):
        return None

def series_prefix(url):
    parts = [x for x in urlparse(url).path.split("/") if x]
    try:
        i = next(i for i, x in enumerate(parts) if x.lower() == "series")
        return "/" + "/".join(parts[:i+2]) + "/" if len(parts) >= i+2 else None
    except StopIteration:
        return None

def chapter_number(url, title=""):
    path = urlparse(url).path.rstrip("/").split("/")[-1]
    m = re.search(r"(?:chapter|ch\.?|الفصل|فصل)\s*(\d+(?:\.\d+)?)", title + " " + path, re.I)
    return m.group(1) if m else (path if re.fullmatch(r"\d+(?:\.\d+)?", path) else None)

def anchors(doc, base):
    for a in doc.find_all("a", href=True):
        u = absolute(a.get("href"), base)
        if u:
            yield a, u

def card_cover(node, base):
    img = node.find("img") if node else None
    if not img:
        return None
    for key in ("data-original", "data-lazy-src", "data-src", "data-image", "src"):
        u = absolute(img.get(key), base)
        if u:
            return u
    return None

def parse_series(doc, base):
    links = list(anchors(doc, base))
    found = {}
    for a, url in links:
        if not series_slug(url):
            continue
        title = txt(a) or a.get("title") or a.get("aria-label") or ""
        if not title:
            continue
        parent = a
        for _ in range(5):
            if not parent.parent or parent.name in ("article", "li"):
                break
            parent = parent.parent
        prefix = series_prefix(url)
        latest = None
        if prefix:
            for ca, cu in links:
                path = urlparse(cu).path
                tail = path[len(prefix):] if path.startswith(prefix) else ""
                if re.fullmatch(r"\d+(?:\.\d+)?/?", tail):
                    latest = {"title": txt(ca) or "الفصل " + (chapter_number(cu) or ""), "url": cu}
                    break
        found[url] = {"id": url, "title": title, "url": url,
                      "cover": card_cover(parent, base), "latest_chapter": latest}
    return list(found.values())

def search(q, page):
    if not q.strip() or len(q) > 120:
        raise HTTPException(400, "q is required and must be at most 120 characters")
    url = BASE + "/search?" + urlencode({"keyword": q.strip(), **({"page": page} if page > 1 else {})})
    doc, final = html(url)
    results = parse_series(soup(doc), final)
    if not results:
        for key in ("q", "s"):
            doc, final = html(BASE + "/search?" + urlencode({key: q.strip(), "page": page}))
            results = parse_series(soup(doc), final)
            if results:
                break
    return results[:50]

def latest(page):
    doc, final = html(BASE + ("/?page=" + str(page) if page > 1 else "/"))
    parsed = soup(doc)

    # FareeqX homepage has a dedicated section titled "اخر الفصول".
    # Each entry contains a manga link followed by its recent chapter links.
    heading = next((
        h for h in parsed.find_all(re.compile(r"^h[1-6]$"))
        if re.sub(r"[\\sـ]", "", txt(h)).replace("أ", "ا").replace("إ", "ا")
        == "اخرالفصول"
    ), None)
    if not heading:
        raise HTTPException(502, "Latest chapters section was not found on FareeqX")

    # Walk upward from the exact heading and select the smallest ancestor
    # that contains the manga cards from this section (not the whole homepage).
    best = []
    container = heading
    for _ in range(10):
        if not container.parent:
            break
        container = container.parent
        items = [x for x in parse_series(container, final) if x["latest_chapter"]]
        if len(items) > len(best):
            best = items
        if len(items) >= 2:
            return items[:50]
        if container.name in ("main", "body", "html"):
            break

    if best:
        return best[:50]
    raise HTTPException(502, "No manga entries found inside FareeqX latest chapters section")

def details(raw):
    manga = safe_url(raw)
    if not series_slug(manga):
        raise HTTPException(400, "Manga URL must be a FareeqX /series/{slug} URL")
    doc, final = html(manga)
    parsed = soup(doc)
    title = txt(parsed.find(["h1", "h2", "h3"]))
    if not title:
        meta = parsed.find("meta", property="og:title")
        title = meta.get("content", "FareeqX") if meta else "FareeqX"
    meta = parsed.find("meta", property="og:image")
    cover = absolute(meta.get("content"), final) if meta else card_cover(parsed, final)
    prefix = series_prefix(final) or series_prefix(manga)
    chapters = {}
    def collect(source, base):
        for a, u in anchors(soup(source), base):
            path = urlparse(u).path
            tail = path[len(prefix):] if prefix and path.startswith(prefix) else ""
            if re.fullmatch(r"\d+(?:\.\d+)?/?", tail):
                name = txt(a) or a.get("title") or "الفصل " + (chapter_number(u) or "")
                chapters[u] = {"id": u, "title": name, "url": u,
                               "chapter_number": chapter_number(u, name), "manga_url": manga}
    collect(doc, final)
    page_nums = set()
    for a, u in anchors(parsed, final):
        p = urlparse(u)
        if p.path.rstrip("/") == urlparse(final).path.rstrip("/"):
            for key in ("page", "paged", "pg"):
                for n in parse_qs(p.query).get(key, []):
                    if n.isdigit() and 1 < int(n) <= 100:
                        page_nums.add(int(n))
    warnings = []
    for n in sorted(page_nums):
        p = urlparse(manga)
        params = parse_qs(p.query)
        params["page"] = [str(n)]
        next_url = urlunparse(p._replace(query=urlencode(params, doseq=True)))
        try:
            more, more_url = html(next_url)
            collect(more, more_url)
        except HTTPException as e:
            warnings.append(str(e.detail))
    chapter_list = sorted(chapters.values(), key=lambda c: float(c["chapter_number"] or -1), reverse=True)
    description = ""
    for selector in ("[class*=description]", "[class*=synopsis]", "[class*=summary]", "[class*=story]"):
        node = parsed.select_one(selector)
        if node and len(txt(node)) > 25:
            description = txt(node)
            break
    if not description:
        meta = parsed.find("meta", attrs={"name": "description"}) or parsed.find("meta", property="og:description")
        description = meta.get("content", "") if meta else ""
    genres = list(dict.fromkeys(txt(x) for x in parsed.select("a[rel=tag],.genres a,.genre a,[class*=genre] a") if txt(x)))
    return {"id": manga, "title": title, "url": manga, "cover": cover,
            "description": description[:6000], "genres": genres[:30], "status": None,
            "chapters": chapter_list, "total_chapters": len(chapter_list),
            "chapters_complete": not warnings and bool(chapter_list),
            "chapter_sources": ["series-page"] + (["series-pagination"] if page_nums else []),
            "chapter_warnings": warnings}

def pages(raw):
    chapter = safe_url(raw)
    path = urlparse(chapter).path
    if not re.fullmatch(r"(?:/index\.php)?/series/[^/]+/\d+(?:\.\d+)?/?", path):
        raise HTTPException(400, "Invalid FareeqX chapter URL")
    doc, final = html(chapter)
    parsed = soup(doc)
    images, seen = [], set()
    noise = re.compile(r"teamx|team-x|logo|avatar|banner|advert|ad[-_/]|loading|placeholder|favicon|sprite|icon|cover", re.I)
    for img in parsed.find_all("img"):
        hint = " ".join(str(img.get(k, "")) for k in ("alt", "class", "id", "data-role"))
        image = None
        for key in ("data-original", "data-original-src", "data-lazy-src", "data-src", "data-image", "data-echo", "src"):
            image = absolute(img.get(key), final)
            if image:
                break
        if not image:
            srcset = img.get("data-srcset") or img.get("data-lazy-srcset") or img.get("srcset")
            if srcset:
                image = absolute(srcset.split(",")[0].strip().split()[0], final)
        if not image:
            continue
        p = urlparse(image)
        pathpart = p.path.lower()
        cdn = p.hostname and (p.hostname == "cdn.fareeqx.com" or p.hostname.endswith(".fareeqx.com"))
        uploaded = bool(cdn and "/uploads/" in pathpart)
        marked = bool(re.search(r"episode|chapter|page|reader|comic|manga[-_ ]?page|صورة|صفحة", hint, re.I))
        if noise.search(hint + " " + pathpart) or re.search(r"/(?:images/manga|assets|build|images/teamx)", pathpart, re.I):
            continue
        if not uploaded and not marked:
            continue
        if image not in seen:
            seen.add(image)
            images.append(image)
        if len(images) >= 2000:
            break
    if not images:
        for raw_image in re.findall(r"""["']((?:https?:)?//[^"'\\\s<>]+)["']""", doc, re.I):
            if not re.search(r"\.(?:jpe?g|png|webp|avif)(?:[?#]|$)", raw_image, re.I):
                continue
            image = absolute(raw_image.replace("\\/", "/"), final)
            if image and image not in seen:
                seen.add(image)
                images.append(image)
            if len(images) >= 2000:
                break
    if not images:
        raise HTTPException(404, "No chapter images found on FareeqX")
    return {"chapter_url": final, "images": images}

def check_auth(value):
    if TOKEN and (value or "").removeprefix("Bearer ").strip() != TOKEN:
        raise HTTPException(401, "Invalid or missing API token")

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        check_auth(request.headers.get("authorization"))
    return await call_next(request)

@app.get("/")
def root():
    return {"name": "FareeqX Python API", "status": "online", "docs": "/docs"}

@app.get("/health")
def health():
    return {"status": "ok", "service": "fareeqx-python-api"}

@app.get("/api/fareeqx/search")
def search_route(q: str = Query(..., min_length=1, max_length=120), page: int = Query(1, ge=1, le=100)):
    result = search(q, page)
    return {"source": "fareeqx", "query": q, "page": page, "count": len(result), "results": result}

@app.get("/api/fareeqx/latest")
def latest_route(page: int = Query(1, ge=1, le=100)):
    result = latest(page)
    return {"source": "fareeqx", "mode": "latest", "page": page, "count": len(result), "results": result}

@app.get("/api/fareeqx/details")
def details_route(url: str = Query(..., min_length=1, max_length=2048)):
    return {"source": "fareeqx", "manga": details(url)}

@app.get("/api/fareeqx/pages")
def pages_route(url: str = Query(..., min_length=1, max_length=2048)):
    chapter = pages(url)
    items = [{"number": i+1, "url": image, "size": None, "ok": True} for i, image in enumerate(chapter["images"])]
    return {"source": "fareeqx", "chapter_url": chapter["chapter_url"], "processing": "lazy",
            "count": len(items), "success": len(items), "failed": 0, "image_concurrency": 0, "images": items}

@app.get("/api/fareeqx")
def api(action: str, q: str | None = None, url: str | None = None, id: str | None = None, page: int = 1):
    if action == "search":
        result = search(q or "", page)
        return {"source": "fareeqx", "query": q, "count": len(result), "results": result}
    if action == "latest":
        result = latest(page)
        return {"source": "fareeqx", "mode": "latest", "page": page, "count": len(result), "results": result}
    if action == "details":
        return {"source": "fareeqx", "manga": details(url or id or "")}
    if action == "pages":
        chapter = pages(url or id or "")
        items = [{"number": i+1, "url": image, "size": None, "ok": True} for i, image in enumerate(chapter["images"])]
        return {"source": "fareeqx", "chapter_url": chapter["chapter_url"], "processing": "lazy",
                "count": len(items), "success": len(items), "failed": 0, "image_concurrency": 0, "images": items}
    raise HTTPException(400, "action must be search, latest, details, or pages")

@app.exception_handler(HTTPException)
async def errors(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), workers=1)
