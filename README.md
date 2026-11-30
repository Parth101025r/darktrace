# DarkTrace development setup

The local frontend uses `backend/dev_server.py`. It stores users, sources,
crawl jobs, cases, and token revocation markers in PostgreSQL; alerts and
threats are stored in MongoDB. PostgreSQL and MongoDB can run locally or be
hosted separately from the API.

## Requirements

- Node.js 18+
- Python 3.11+
- PostgreSQL and MongoDB URLs reachable from the backend

## Configure and run the backend

From the repository root, open a PowerShell terminal:

```powershell
cd backend
Copy-Item .env.example .env
# Set DATABASE_URL, MONGO_URL, JWT_SECRET_KEY, and CORS_ORIGINS in .env.
python -m pip install -r requirements-dev.txt
uvicorn dev_server:app --reload --port 8000
```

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
- Dashboard counts, sources, and queued crawl jobs in PostgreSQL
- Alerts and threat intelligence in MongoDB
- Crawling is not started; jobs remain queued and no URLs are fetched

The production-oriented `backend/main.py` is a separate, incomplete entry
point and is not the local frontend API. Use `uvicorn dev_server:app` for this
setup.

## Verify

```powershell
cd backend
python -m pytest
cd ..\frontend
npm run build
```
