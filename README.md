# DarkTrace development setup

The local frontend uses `backend/dev_server.py`. It stores users, sources,
crawl jobs, cases, and token revocation markers in PostgreSQL; alerts, threats,
and normalized crawler records are stored in MongoDB. Manual crawl jobs run the
real pipeline in `crawller/` and ingest through the backend API.

## Requirements

- Node.js 18+
- Python 3.11+
- PostgreSQL and MongoDB URLs reachable from the backend

## Configure and run the backend

From the repository root, open a PowerShell terminal:

```powershell
Set-Location backend
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Edit .env locally: set DATABASE_URL, MONGO_URL, and JWT_SECRET_KEY.
python -m pip install -r requirements-dev.txt
uvicorn dev_server:app --reload --port 8000
```

Keep credentials in `backend/.env` or your hosting provider's secret
configuration. Do not put database URLs containing passwords in source files,
README content, or version control. `.env` is ignored by Git.

The crawler has its own registry database. In development it defaults to
`crawller/data/backend_registry.db` (SQLite); set `CRAWLER_DATABASE_URL` to a
durable SQLAlchemy-compatible URL when deploying. Set
`CRAWLER_INGEST_API_KEY` in the backend environment and use the same value for
the crawler's `BACKEND_API_KEY`. `CRAWLER_INGEST_URL` defaults to
`http://127.0.0.1:8000/api/v1/ingest`; configure it if the backend listens on a
different host or port.

`db_utils.init_schema()` applies the canonical, idempotent
[`database/SQL/schema.sql`](database/SQL/schema.sql) at startup. The
development API also creates its MongoDB indexes at startup. For hosted
deployments, configure the same variables directly on the backend host rather
than copying `.env` files between services. Set `CORS_ORIGINS` to a JSON array
containing the deployed frontend origin, and set `VITE_API_URL` in the
frontend's build environment to the backend URL.

Optional MongoDB seed data can be loaded from the repository root with
`python -m database.noSQL.seed`; provide `MONGO_URL` and `MONGO_DB` in that
process environment if using non-local database settings.

Check backend and database connectivity:

```powershell
Invoke-RestMethod http://localhost:8000/health
```

## Run the frontend

In another PowerShell terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Open [http://localhost:5173](http://localhost:5173), create an account, and
sign in. The Vite development server proxies API requests to the local backend.

## Current backend coverage

- Register, sign in, sign out, token refresh, and session validation
- Sources and crawl jobs in PostgreSQL
- Authorized source crawling through the real fetch, extraction, normalization,
  quality, deduplication, and ingestion pipeline in `crawller/`
- Idempotent crawler ingestion and stored normalized records in MongoDB
- Alerts and threat intelligence in MongoDB
- The frontend shows only registered sources, actual crawl jobs, and crawler
  records returned by the backend. It does not generate sample crawler activity
  or seeded threat cards. Collected content is not presented as a threat
  classification.

Sources require a valid authorization reference and an absolute HTTP(S) URL
before a job can be queued. The crawler fetches only the registered URL; it
does not follow discovered links.

The production-oriented `backend/main.py` is a separate, incomplete entry
point and is not the local frontend API. Use `uvicorn dev_server:app` for this
setup.

## Verify

```powershell
Set-Location backend
python -m pytest
Set-Location ..\frontend
npm run build
```
