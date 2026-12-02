"""DarkTrace development API — now backed by real databases.

This is the API the frontend runs against in development
(``uvicorn dev_server:app --reload --port 8000``). It used to keep
accounts, sessions, sources and jobs in memory and alerts in Redis,
so everything except alerts vanished on every restart. Since the
database integration it stores:

  PostgreSQL (``backend/db_utils.py`` + ``database/SQL/schema.sql``) —
  users, sources, crawl jobs, cases, and hashed revoked-token markers.
  MongoDB (``backend/app/services/mongo_store.py``,
  collections in ``database/noSQL/``) — alerts, threats, and crawler records.

Redis is no longer used by this backend at all.

Setup (see ``database/SQL/README.md`` and ``backend/.env.example``)::

    # Create/provision PostgreSQL and MongoDB separately; set their URLs in the backend environment.
    Copy-Item .env.example .env
    uvicorn dev_server:app --reload --port 8000

From the repository root, optionally load Mongo seed data with
``python -m database.noSQL.seed`` (set ``MONGO_URL`` / ``MONGO_DB`` in that
process environment when they differ from the local defaults).

Frontend and crawler endpoints include:
  POST /api/v1/auth/register  POST /api/v1/auth/token
  POST /api/v1/auth/refresh   POST /api/v1/auth/logout
  GET  /api/v1/auth/me
  GET  /api/v1/alerts         POST /api/v1/alerts
  GET  /api/v1/threats        GET  /api/v1/threats/{threat_id}
  PATCH /api/v1/threats/{threat_id}
  GET  /api/v1/dashboard/summary
  GET  /api/v1/sources        POST /api/v1/sources
  GET  /api/v1/crawl-jobs     POST /api/v1/crawl-jobs (runs the M2 crawler)
  POST /api/v1/ingest         GET  /api/v1/crawler/records

Auth is JWT (``backend/app/core/security.py``: scrypt passwords, 15-minute
access tokens, 7-day refresh tokens). Revocation markers are SHA-256 hashes
stored in the existing SQL ``refresh_tokens`` table, so raw JTIs are not
stored and revoked tokens remain rejected after a restart.

What is still NOT wired up here:
the production ``backend/main.py`` (its ES / Neo4j / MinIO / SIEM /
blockchain services are missing from the repo), cases, investigations
and evidence endpoints, and SIEM forwarding (alerts only record
``sent_to_siem`` for high/critical).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hmac
import json
import logging
import os
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

load_dotenv()

import db_utils as db  # noqa: E402
from app.api.v1.auth import _issue as _issue_tokens  # noqa: E402  (same JWT stack)
from app.core.security import (  # noqa: E402
    ACCESS,
    REFRESH,
    TokenError,
    decode_token,
    hash_password,
    revoke_token as revoke_token_in_memory,
    verify_password,
)
from app.schemas.auth import RefreshRequest, RegisterRequest  # noqa: E402
from app.services import mongo_store  # noqa: E402
from app.services import user_store  # noqa: E402

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast, like app/main_jwt_demo.py: a dev server that silently
    # runs without its databases is worse than one that refuses to start.
    await db.init_pool()
    try:
        await db.init_schema()
        await mongo_store.init_mongo_store()
        yield
    finally:
        try:
            await mongo_store.close_mongo_store()
        finally:
            await db.close_pool()


try:
    _cors_origins = json.loads(os.getenv("CORS_ORIGINS", '["http://localhost:5173"]'))
except json.JSONDecodeError as exc:
    raise RuntimeError("CORS_ORIGINS must be a JSON array of origins") from exc
if not isinstance(_cors_origins, list) or not all(isinstance(origin, str) for origin in _cors_origins):
    raise RuntimeError("CORS_ORIGINS must be a JSON array of origins")


app = FastAPI(title="DarkTrace development API", version="0.2.0-dev", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------- auth


def _user_out(user: dict) -> dict:
    return {
        "usr_id": user["usr_id"],
        "username": user["username"],
        "email": user["email"],
        "role": user.get("role", "analyst"),
        "mfa_enabled": user.get("mfa_enabled", False),
        "status": user.get("status", "active"),
        "created_at": user["created_at"],
        "last_login_at": user.get("last_login_at"),
    }


async def _revoke_in_db(payload: dict, token_type: str) -> None:
    """Revoke one JWT durably (Postgres) and in-process (security.py)."""
    jti = payload.get("jti")
    username = payload.get("sub")
    exp = payload.get("exp")
    if not jti or not username or not exp:
        return
    user = await user_store.get_user(username)
    if not user:
        return
    expires_at = datetime.fromtimestamp(exp, tz=timezone.utc)
    await db.revoke_token(jti, user["usr_id"], token_type, expires_at)
    revoke_token_in_memory(jti)


async def _current_user(authorization: str = Header(default="")) -> dict:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    try:
        payload = decode_token(authorization[len("Bearer "):], ACCESS)
    except TokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    # Durable revocation check — decode_token only knows the in-memory set.
    if await db.is_token_revoked(payload["jti"], ACCESS):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    user = await user_store.get_user(payload["sub"])
    if not user or user["status"] != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    return user


@app.get("/health", tags=["System"])
async def health() -> dict:
    pg = await db.health_check()
    mg = await mongo_store.mongo_health_check()
    return {
        "status": "ok" if pg["ok"] and mg["ok"] else "degraded",
        "service": "darktrace-development-api",
        "storage": {"postgres": pg, "mongodb": mg},
    }


@app.post("/api/v1/auth/register", status_code=status.HTTP_201_CREATED, tags=["Auth"])
async def register(payload: RegisterRequest) -> dict:
    try:
        user = await user_store.create_user(
            payload.username, payload.email, hash_password(payload.password)
        )
    except db.DuplicateError:
        raise HTTPException(status_code=409, detail="Username or email already exists")
    return _user_out(user)


@app.post("/api/v1/auth/token", tags=["Auth"])
async def login(request: Request) -> dict:
    form = parse_qs((await request.body()).decode("utf-8"))
    username = form.get("username", [""])[0]
    password = form.get("password", [""])[0]
    user = await user_store.get_user(username)
    # Dummy hash keeps the timing the same whether the user exists or not.
    ok = verify_password(password, user["password_hash"] if user else "scrypt$AAAA$AAAA")
    if not user or not ok or user["status"] != "active":
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    await db.record_login(user["usr_id"])
    return _issue_tokens(user["username"]).model_dump()


@app.post("/api/v1/auth/refresh", tags=["Auth"])
async def refresh(body: RefreshRequest) -> dict:
    try:
        payload = decode_token(body.refresh_token, REFRESH)
    except TokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")
    if await db.is_token_revoked(payload["jti"], REFRESH):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")
    # Rotation: the old refresh token is single-use.
    await _revoke_in_db(payload, "refresh")
    return _issue_tokens(payload["sub"]).model_dump()


@app.post(
    "/api/v1/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=["Auth"],
)
async def logout(
    body: RefreshRequest,
    authorization: str = Header(default=""),
) -> Response:
    if authorization.startswith("Bearer "):
        try:
            await _revoke_in_db(decode_token(authorization[len("Bearer "):], ACCESS), "access")
        except TokenError:
            pass
    try:
        await _revoke_in_db(decode_token(body.refresh_token, REFRESH), "refresh")
    except TokenError:
        pass
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/v1/auth/me", tags=["Auth"])
async def me(user: dict = Depends(_current_user)) -> dict:
    return _user_out(user)


# ------------------------------------------------------------------- alerts


class AlertPayload(BaseModel):
    title: str = Field(min_length=1)
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    ioc: str | None = None
    type: str | None = None
    source: str | None = None
    description: str | None = None


@app.get("/api/v1/alerts", tags=["Alerting"])
async def list_alerts(
    severity: str | None = None, _: dict = Depends(_current_user)
) -> list[dict]:
    if severity and severity not in ("critical", "high", "medium", "low"):
        raise HTTPException(status_code=422, detail="Invalid severity")
    return await mongo_store.list_alerts(severity=severity)


@app.post("/api/v1/alerts", status_code=status.HTTP_201_CREATED, tags=["Alerting"])
async def create_alert(payload: AlertPayload, user: dict = Depends(_current_user)) -> dict:
    return await mongo_store.create_alert(
        title=payload.title,
        severity=payload.severity,
        ioc=payload.ioc,
        type=payload.type,
        source=payload.source,
        description=payload.description,
        created_by=user["usr_id"],
    )


# ------------------------------------------------------------------ threats


class ThreatPatch(BaseModel):
    status: Literal["active", "triaged", "contained", "closed", "false_positive"] | None = None
    case_id: str | None = None
    assigned_to: str | None = None


@app.get("/api/v1/threats", tags=["Threat Intelligence"])
async def list_threats(
    severity: str | None = None,
    category: str | None = None,
    status_filter: str | None = None,
    source_id: str | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
    _: dict = Depends(_current_user),
) -> list[dict]:
    return await mongo_store.list_threats(
        severity=severity, category=category, status=status_filter,
        source_id=source_id, q=q, limit=limit, offset=offset,
    )


@app.get("/api/v1/threats/{threat_id}", tags=["Threat Intelligence"])
async def get_threat(threat_id: str, _: dict = Depends(_current_user)) -> dict:
    threat = await mongo_store.get_threat(threat_id)
    if not threat:
        raise HTTPException(status_code=404, detail="Threat not found")
    return threat


@app.patch("/api/v1/threats/{threat_id}", tags=["Threat Intelligence"])
async def patch_threat(
    threat_id: str, payload: ThreatPatch, _: dict = Depends(_current_user)
) -> dict:
    try:
        threat = await mongo_store.update_threat(
            threat_id, payload.model_dump(exclude_unset=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not threat:
        raise HTTPException(status_code=404, detail="Threat not found")
    return threat


# ---------------------------------------------------------------- dashboard


@app.get("/api/v1/dashboard/summary", tags=["Dashboard"])
async def dashboard_summary(_: dict = Depends(_current_user)) -> dict:
    cases = await db.count_cases()
    return {
        "total_cases": cases["total"],
        "open_cases": cases["open"],
        "alerts_by_severity": await mongo_store.alerts_by_severity(),
        "total_threats": await mongo_store.count_threats(),
    }


# ------------------------------------------------------------------ sources


class SourcePayload(BaseModel):
    name: str = Field(min_length=1)
    source_type: Literal["onion_site", "forum", "marketplace", "paste", "blog", "i2p_site"]
    onion_addr: str | None = None
    auth_ref: str = Field(min_length=1, description="Legal authorization record — mandatory")
    crawl_policy: dict = Field(default_factory=dict)
    health: dict = Field(default_factory=dict)


@app.get("/api/v1/sources", tags=["Sources"])
async def list_sources(
    status_filter: str | None = None, _: dict = Depends(_current_user)
) -> list[dict]:
    try:
        return await db.list_sources(status=status_filter)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/v1/sources", status_code=status.HTTP_201_CREATED, tags=["Sources"])
async def create_source(payload: SourcePayload, user: dict = Depends(_current_user)) -> dict:
    try:
        return await db.create_source(
            payload.name, payload.source_type, payload.auth_ref, user["usr_id"],
            onion_addr=payload.onion_addr,
            crawl_policy=payload.crawl_policy,
            health=payload.health,
        )
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# --------------------------------------------------------------- crawl jobs


class CrawlJobPayload(BaseModel):
    intent_id: str = Field(min_length=1)
    source_id: str
    kind: Literal["scheduled", "incremental", "manual"] = "manual"


@app.get("/api/v1/crawl-jobs", tags=["Crawl Jobs"])
async def list_crawl_jobs(
    state: str | None = None, _: dict = Depends(_current_user)
) -> list[dict]:
    try:
        return await db.list_crawl_jobs(state=state)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/v1/crawl-jobs", status_code=status.HTTP_201_CREATED, tags=["Crawl Jobs"])
async def create_crawl_job(
    payload: CrawlJobPayload,
    background_tasks: BackgroundTasks,
    _: dict = Depends(_current_user),
) -> dict:
    source = await db.get_source(payload.source_id)
    if not source or source["status"] != "active":
        raise HTTPException(status_code=404, detail="Active source not found")
    auth_ref = source.get("auth_ref")
    if not isinstance(auth_ref, str) or not auth_ref.strip():
        raise HTTPException(status_code=403, detail="Source has no authorization record")
    url = source.get("onion_addr")
    parsed_url = urlsplit(url or "")
    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        raise HTTPException(status_code=422, detail="Source must have an absolute HTTP(S) URL")
    try:
        job = await db.create_crawl_job(payload.intent_id, payload.source_id, payload.kind)
    except db.ReferenceViolationError:
        raise HTTPException(status_code=404, detail="Active source not found")
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    background_tasks.add_task(_run_crawler_job, job, source)
    return job


def _crawler_ingest_key() -> str:
    key = os.getenv("CRAWLER_INGEST_API_KEY") or os.getenv("BACKEND_API_KEY") or "mock-api-key"
    if os.getenv("APP_ENV") == "production" and key == "mock-api-key":
        raise HTTPException(status_code=503, detail="Configure a non-default crawler API key")
    return key


@app.post("/api/v1/ingest", tags=["Crawler Ingestion"])
async def ingest_crawler_record(
    payload: dict,
    idempotency_key: str = Header(default="", alias="X-Idempotency-Key"),
    api_key: str = Header(default="", alias="X-API-Key"),
) -> Response:
    if not hmac.compare_digest(api_key, _crawler_ingest_key()):
        raise HTTPException(status_code=401, detail="Invalid crawler API key")
    record_id = payload.get("record_id")
    if not isinstance(record_id, str) or not record_id or idempotency_key != record_id:
        raise HTTPException(status_code=422, detail="X-Idempotency-Key must match record_id")
    if not all(isinstance(payload.get(key), str) and payload[key].strip() for key in ("source", "url", "content")):
        raise HTTPException(status_code=422, detail="Crawler record requires source, url and content")
    if not isinstance(payload.get("provenance"), dict):
        raise HTTPException(status_code=422, detail="Crawler record requires provenance")
    inserted = await mongo_store.insert_crawler_record(payload)
    return Response(status_code=201 if inserted else 409)


@app.get("/api/v1/crawler/records", tags=["Crawler Ingestion"])
async def list_crawler_records(
    limit: int = 100, offset: int = 0, _: dict = Depends(_current_user)
) -> dict:
    if limit < 1 or limit > 1000 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-1000 and offset >= 0")
    records = await mongo_store.list_crawler_records(limit=limit, offset=offset)
    return {"records": records, "total": await mongo_store.count_crawler_records()}


async def _run_crawler_job(job: dict, source: dict) -> None:
    try:
        await db.start_job(job["job_id"])
        metrics = await run_in_threadpool(_execute_actual_crawler, source, job["intent_id"])
        if metrics["fetch_failed"] or metrics["ingest_failed"]:
            errors = []
            if metrics["fetch_failed"]:
                errors.append(f'{metrics["fetch_failed"]} fetch(es) failed')
            if metrics["ingest_failed"]:
                errors.append(f'{metrics["ingest_failed"]} record(s) failed ingestion')
            await db.fail_job(job["job_id"], "; ".join(errors), stats=metrics)
            return
        await db.finish_job(job["job_id"], stats=metrics)
    except Exception as exc:
        try:
            await db.fail_job(job["job_id"], f"{type(exc).__name__}: {exc}")
        except db.DatabaseError:
            logger.exception("Could not persist crawler job failure", extra={"job_id": job["job_id"]})
        logger.exception("Crawler job failed", extra={"job_id": job["job_id"]})


def _execute_actual_crawler(source: dict, run_id: str) -> dict:
    from app.services.crawler_runtime import run_source_pipeline

    return run_source_pipeline(source, run_id)
