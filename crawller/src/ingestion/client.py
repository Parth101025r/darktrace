"""
Backend ingestion adapter.

Sends validated, non-duplicate NormalizedRecords to the backend via HTTP POST.
Idempotency: uses record_id as the idempotency key so retries never double-ingest.

The real backend interface is documented in docs/INTERFACE.md.
When BACKEND_INGEST_URL points to the mock, the mock echoes back the record_id.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import httpx
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from tenacity.wait import wait_base

from src.shared.config import settings
from src.shared.logging import get_logger
from src.shared.models import NormalizedRecord

log = get_logger(__name__)

_TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})


class _TransientIngestError(Exception):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"transient_status:{status}")
        self.status = status
        self.body = body


@dataclass
class IngestionResult:
    record_id: str
    success: bool
    status_code: int | None = None
    error: str | None = None
    skipped: bool = False   # True if backend said "already ingested"


class BackendIngestionClient:
    """
    HTTP client for backend ingestion.
    - Attaches X-Idempotency-Key: <record_id> (safe to retry)
    - Attaches X-API-Key from config
    - Reuses one connection pool for all calls
    - Retries transient failures (network errors, 429, 5xx) with exponential backoff
    - Never raises for delivery failures: returns IngestionResult(success=False)
    """

    def __init__(self, wait: wait_base | None = None) -> None:
        self._url = settings.backend_ingest_url
        self._api_key = settings.backend_api_key
        self._wait: wait_base = wait or wait_exponential(multiplier=2, min=1, max=10)
        self._client: httpx.Client | None = None
        self._lock = threading.Lock()

    def _get_client(self) -> httpx.Client:
        with self._lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.Client(timeout=settings.ingest_timeout_s)
            return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    def __enter__(self) -> BackendIngestionClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _post(self, record: NormalizedRecord) -> httpx.Response:
        resp = self._get_client().post(
            self._url,
            json=record.to_ingest_dict(),
            headers={
                "X-Idempotency-Key": record.record_id,
                "X-API-Key": self._api_key,
                "Content-Type": "application/json",
            },
        )
        if resp.status_code in _TRANSIENT_STATUSES:
            raise _TransientIngestError(resp.status_code, resp.text[:200])
        return resp

    def ingest(self, record: NormalizedRecord) -> IngestionResult:
        """POST a single record. Only call for valid, non-duplicate records."""
        retrying = Retrying(
            retry=retry_if_exception_type(
                (httpx.TimeoutException, httpx.NetworkError, _TransientIngestError)
            ),
            stop=stop_after_attempt(settings.max_retries),
            wait=self._wait,
            reraise=False,
        )
        try:
            resp = retrying(self._post, record)
        except RetryError as exc:
            cause = exc.last_attempt.exception()
            status = cause.status if isinstance(cause, _TransientIngestError) else None
            error = f"{type(cause).__name__}: {cause}"
            log.error("ingest_failed", record_id=record.record_id, status=status, error=error)
            return IngestionResult(record_id=record.record_id, success=False,
                                   status_code=status, error=error)
        except Exception as exc:  # non-retryable (e.g. invalid URL)
            log.error("ingest_error", record_id=record.record_id, error=str(exc))
            return IngestionResult(record_id=record.record_id, success=False, error=str(exc))

        if resp.status_code == 409:
            # Already ingested (idempotent)
            log.info("ingest_skipped_duplicate", record_id=record.record_id)
            return IngestionResult(record_id=record.record_id, success=True,
                                   status_code=resp.status_code, skipped=True)

        if resp.status_code in (200, 201):
            log.info("ingest_success", record_id=record.record_id, status=resp.status_code)
            return IngestionResult(record_id=record.record_id, success=True,
                                   status_code=resp.status_code)

        log.error("ingest_failed", record_id=record.record_id,
                  status=resp.status_code, body=resp.text[:200])
        return IngestionResult(record_id=record.record_id, success=False,
                               status_code=resp.status_code, error=resp.text[:200])

    def ingest_batch(self, records: list[NormalizedRecord]) -> list[IngestionResult]:
        return [self.ingest(rec) for rec in records]
