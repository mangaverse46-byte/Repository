# FareeqX Python API

Standalone FareeqX scraper for Railway, powered by Python, cloudscraper, FastAPI and BeautifulSoup.

## Features
- Search manga: `/api/fareeqx/search?q=solo%20leveling&page=1`
- Latest manga: `/api/fareeqx/latest?page=1`
- Manga details and chapter pagination: `/api/fareeqx/details?url=FULL_MANGA_URL`
- Original chapter image URLs in page order: `/api/fareeqx/pages?url=FULL_CHAPTER_URL`
- Unified endpoint: `/api/fareeqx?action=search&q=...` (also `latest`, `details`, `pages`)
- No image processing, proxying, database, or image storage.

## Railway
Deploy this repository from `main`, generate a public domain, and set `API_TOKEN` to a long random secret. The app binds to Railway's injected `PORT`, uses one worker for low memory usage, and exposes `/health` as its healthcheck.

All `/api/*` routes accept `Authorization: Bearer YOUR_API_TOKEN`. If `API_TOKEN` is unset, authentication is disabled; set it before making the service public.

## Connect the TypeScript engine
Set `FAREEQX_API_URL` to the Railway public base URL (no trailing slash) and `FAREEQX_API_TOKEN` to the same secret. The existing TypeScript source adapter must call these endpoints and map the JSON response to its current adapter contract.

## Local run
`python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt`

`API_TOKEN=local-secret uvicorn main:app --host 0.0.0.0 --port 8000`

Interactive API docs: `/docs`.
