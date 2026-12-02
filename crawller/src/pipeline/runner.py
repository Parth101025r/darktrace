"""
Pipeline runner: coordinates the full Source -> Backend flow for one source.

Flow:
  Source Registry (auth gate)
  -> Crawl Engine (fetch; enforces the source's crawl policy)
  -> Extraction (parse)
  -> Normalization (normalize)
  -> Quality (validate + dedup, shared across runs)
  -> Backend Ingestion (ingest valid, non-duplicate records)
  -> Metrics update

Incremental state (ETag / Last-Modified / content hash) is only advanced once a
record has been delivered (or deliberately dropped as invalid/duplicate). If
ingestion fails the state is left untouched so the next crawl re-fetches the
content instead of skipping it as "unchanged".
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

from src.crawler.checkpoint import CrawlCheckpointStore
from src.crawler.engine import CrawlEngine, CrawlResult
from src.extraction.parsers import ExtractionResult, get_parser_for
from src.ingestion.client import BackendIngestionClient
from src.monitoring.metrics import PipelineMetrics
from src.normalization.normalizer import normalize
from src.quality.validator import QualityChecker, build_dedup_store
from src.registry.db import SessionLocal
from src.registry.service import AuthorizationError, RegistryService
from src.shared.config import settings
from src.shared.logging import configure_logging, get_logger

log = get_logger(__name__)

# Module-level shared instances (reused across tasks in the same worker process)
_crawl_engine = CrawlEngine()
_ingest_client = BackendIngestionClient()

# Lazy module-level checkpoint store (file-based SQLite) for crash/resume.
# Built on first use from settings.crawl_checkpoint_db; tests pass their own.
_checkpoint_store: CrawlCheckpointStore | None = None

# Shared quality checker: dedup state must outlive a single pipeline run,
# otherwise duplicates across sources/runs can never be detected.
_quality_checker: QualityChecker | None = None
_init_lock = threading.Lock()


def _get_default_checkpoint_store() -> CrawlCheckpointStore:
    global _checkpoint_store
    with _init_lock:
        if _checkpoint_store is None:
            _checkpoint_store = CrawlCheckpointStore(settings.crawl_checkpoint_db)
        return _checkpoint_store


def get_quality_checker() -> QualityChecker:
    """Return the process-wide QualityChecker (store chosen by DEDUP_BACKEND)."""
    global _quality_checker
    with _init_lock:
        if _quality_checker is None:
            _quality_checker = QualityChecker(build_dedup_store())
        return _quality_checker


def run_pipeline_for_source(
    source_id: str,
    run_id: str | None = None,
    checkpoint_store: CrawlCheckpointStore | None = None,
    quality: QualityChecker | None = None,
) -> dict[str, Any]:
    """
    Run the complete pipeline for one source.
    Returns a metrics dict.
    Raises AuthorizationError if the source has no valid auth record.
    """
    run_id = run_id or str(uuid.uuid4())[:8]
    configure_logging(run_id=run_id)

    metrics = PipelineMetrics(run_id=run_id)
    db = SessionLocal()
    registry = RegistryService(db)
    checker = quality if quality is not None else get_quality_checker()
    store = checkpoint_store if checkpoint_store is not None else _get_default_checkpoint_store()
    job_id: str | None = None

    def _finish(state: str, error: str | None = None) -> None:
        if job_id:
            registry.update_job(job_id, state=state, stats=metrics.to_dict(), error=error,
                                finished_at=datetime.now(UTC))

    try:
        # 1. Authorization gate
        source = registry.get_source(source_id)
        if not source:
            raise ValueError(f"Source {source_id} not found")
        if not source.is_queueable():
            raise AuthorizationError(f"Source {source_id} is not authorized for crawling")

        log.info("pipeline_start", source_id=source_id, url=source.url, run_id=run_id)

        job = registry.create_job(source_id=source_id, run_id=run_id)
        job_id = job.id
        registry.update_job(job_id, state="running", started_at=datetime.now(UTC))

        # Record an in-flight checkpoint so an interrupted run can resume.
        store.save_checkpoint(source_id, run_id, source.url, "running")

        # 2. Fetch (the source's own crawl policy is enforced by the engine)
        crawl_result: CrawlResult = _crawl_engine.fetch(
            source_id=source_id,
            url=source.url,
            crawl_run_id=run_id,
            etag=source.etag,
            last_modified=source.last_modified,
            previous_hash=(source.crawl_cursor or {}).get("last_content_hash"),
            policy=source.crawl_policy,
        )

        registry.update_health(
            source_id=source_id,
            success=crawl_result.success or crawl_result.skipped,
            response_ms=crawl_result.response_ms,
        )
        metrics.record_fetch(
            success=crawl_result.success,
            skipped=crawl_result.skipped,
            response_ms=crawl_result.response_ms,
        )

        if crawl_result.skipped:
            log.info("pipeline_skipped_incremental", source_id=source_id,
                     reason=crawl_result.skip_reason)
            _finish("done")
            store.mark_complete(source_id, run_id)
            return metrics.to_dict()

        if not crawl_result.success:
            log.warning("pipeline_fetch_failed", source_id=source_id, error=crawl_result.error)
            _finish("failed", crawl_result.error)
            store.save_checkpoint(source_id, run_id, source.url, "failed")
            return metrics.to_dict()

        # 3. Extract (format-aware: detect rss/atom/json from content-type/URL/sniff,
        # else fall back to the source-type parser)
        parser = get_parser_for(
            source.source_type,
            content_type=crawl_result.headers.get("content-type"),
            url=crawl_result.url,
            raw_bytes=crawl_result.raw_bytes,
        )
        extraction: ExtractionResult = parser(
            crawl_result.raw_bytes, crawl_result.final_url or crawl_result.url, source.source_type
        )
        metrics.record_extraction(success=extraction.success)
        if not extraction.success:
            log.warning("pipeline_extraction_failed", source_id=source_id, error=extraction.error)
            # Still continue to normalization; normalizer will flag it

        # 4. Normalize
        record = normalize(crawl_result, extraction, source_type=source.source_type)
        metrics.record_normalization(success=record.is_valid)

        # 5. Quality / dedup
        qr = checker.check(record)
        metrics.record_quality(valid=qr.is_valid, duplicate=qr.is_duplicate,
                               dup_type=qr.duplicate_type)

        # 6. Ingest (only valid, non-duplicate records)
        ingest_failed_error: str | None = None
        if qr.is_valid and not qr.is_duplicate:
            ingest_result = _ingest_client.ingest(record)
            metrics.record_ingestion(success=ingest_result.success, skipped=ingest_result.skipped)
            if not ingest_result.success:
                ingest_failed_error = ingest_result.error or f"status:{ingest_result.status_code}"
        else:
            reason = "invalid" if not qr.is_valid else "duplicate"
            log.info("pipeline_record_skipped", source_id=source_id, reason=reason,
                     errors=qr.validation_errors)

        if ingest_failed_error is not None:
            # Do NOT advance the incremental state: the content must be re-fetched,
            # and its fingerprints must be forgotten or the retry would look like a duplicate.
            checker.release(record)
            log.error("pipeline_ingest_failed", source_id=source_id, error=ingest_failed_error)
            _finish("failed", f"ingest_failed: {ingest_failed_error}")
            store.save_checkpoint(source_id, run_id, source.url, "failed")
            return metrics.to_dict()

        # Delivered (or deliberately dropped): advance incremental state.
        registry.update_cursor(source_id, {
            "last_content_hash": crawl_result.content_hash_sha256,
            "last_run_id": run_id,
        })
        new_etag = crawl_result.headers.get("etag")
        new_lm = crawl_result.headers.get("last-modified")
        if new_etag or new_lm:
            registry.update_etag(source_id, new_etag, new_lm)

        _finish("done")
        store.mark_complete(source_id, run_id)
        log.info("pipeline_done", source_id=source_id, **metrics.to_dict())
        return metrics.to_dict()

    except AuthorizationError:
        # Gate blocked the run before any checkpoint was written; nothing to resume.
        raise
    except Exception as exc:
        # A crash leaves the 'running' checkpoint in place so resume can pick it up.
        log.error("pipeline_error", source_id=source_id, error=str(exc))
        try:
            _finish("failed", f"{type(exc).__name__}: {exc}")
        except Exception:  # pragma: no cover - never mask the original error
            db.rollback()
        raise
    finally:
        db.close()


def resume_interrupted_crawls(
    checkpoint_store: CrawlCheckpointStore | None = None,
) -> dict[str, Any]:
    """Re-run crawls that were interrupted (left in 'running'/'checkpointed').

    Lists interrupted checkpoints and re-executes each via ``run_pipeline_for_source``
    in-process, reusing the original run_id so the checkpoint row transitions to
    'done' on success. Does not touch the authorization gate or flow shape.

    Only call this when no worker is mid-crawl (e.g. at start-up): a crawl that is
    still running elsewhere would otherwise be executed twice.
    """
    store = checkpoint_store if checkpoint_store is not None else _get_default_checkpoint_store()
    interrupted = store.list_interrupted()
    results: dict[str, Any] = {"interrupted": len(interrupted), "rerun": [], "errors": []}
    log.info("resume_interrupted_start", interrupted=len(interrupted))

    for cp in interrupted:
        source_id = cp["source_id"]
        run_id = cp["run_id"]
        try:
            metrics = run_pipeline_for_source(
                source_id=source_id, run_id=run_id, checkpoint_store=store
            )
            results["rerun"].append({"source_id": source_id, "run_id": run_id, "metrics": metrics})
        except Exception as exc:
            log.error("resume_interrupted_error", source_id=source_id, run_id=run_id,
                      error=str(exc))
            results["errors"].append({"source_id": source_id, "run_id": run_id, "error": str(exc)})

    log.info("resume_interrupted_done", rerun=len(results["rerun"]), errors=len(results["errors"]))
    return results


def probe_source_health(source_id: str) -> dict[str, Any]:
    """Light probe (HEAD, falling back to a streamed GET) that updates health state.

    Only authorized, queueable sources are probed, through the same proxy
    configuration as the crawler. Never follows redirects.
    """
    db = SessionLocal()
    registry = RegistryService(db)
    try:
        source = registry.get_source(source_id)
        if not source:
            return {"error": "not_found"}
        if not source.is_queueable():
            return {"error": "not_authorized", "source_id": source_id}

        t0 = time.monotonic()
        success = False
        try:
            with _crawl_engine._build_client(timeout=10) as client:
                resp = client.head(source.url)
                if resp.status_code in (405, 501):
                    with client.stream("GET", source.url) as get_resp:
                        status = get_resp.status_code
                else:
                    status = resp.status_code
            success = status < 400
        except httpx.HTTPError as exc:
            log.warning("probe_failed", source_id=source_id, error=str(exc))
        response_ms = (time.monotonic() - t0) * 1000

        updated = registry.update_health(
            source_id, success=success, response_ms=response_ms, touch_crawl=False
        )
        return {"source_id": source_id, "health": updated.health_status if updated else "unknown"}
    finally:
        db.close()


def mark_source_dead(source_id: str, error: str) -> None:
    """Deactivate a source after max retries were exceeded (dead-letter)."""
    from src.registry.models import CrawlJob

    db = SessionLocal()
    registry = RegistryService(db)
    try:
        source = registry.get_source(source_id)
        if source:
            source.is_active = False
            source.health_status = "unavailable"
            job = (
                db.query(CrawlJob)
                .filter(CrawlJob.source_id == source_id)
                .order_by(CrawlJob.created_at.desc())
                .first()
            )
            if job:
                job.state = "dead"
                job.error = error[:1000]
            db.commit()
            log.error("source_marked_dead", source_id=source_id, error=error)
    finally:
        db.close()


def schedule_due_sources() -> dict[str, Any]:
    """Enqueue crawl tasks for sources whose crawl frequency has elapsed.

    Skips sources that are currently unavailable (they are handled by
    ``schedule_health_probes``) and sources that already have a live job.
    """
    from src.crawler.queue import crawl_source

    db = SessionLocal()
    registry = RegistryService(db)
    run_id = str(uuid.uuid4())[:8]
    try:
        enqueued = skipped_unavailable = skipped_busy = 0
        for source in registry.list_due_sources():
            if source.health_status == "unavailable":
                skipped_unavailable += 1
                continue
            if registry.has_active_job(source.id):
                skipped_busy += 1
                continue
            crawl_source.apply_async(
                kwargs={"source_id": source.id, "run_id": run_id}, queue="crawl"
            )
            enqueued += 1

        log.info("scheduler_done", enqueued=enqueued, skipped_unavailable=skipped_unavailable,
                 skipped_busy=skipped_busy)
        return {"run_id": run_id, "enqueued": enqueued,
                "skipped_unavailable": skipped_unavailable, "skipped_busy": skipped_busy}
    finally:
        db.close()


def schedule_health_probes() -> dict[str, Any]:
    """Enqueue a health probe for every queueable source currently unavailable,
    so a recovered source returns to the crawl rotation."""
    from src.crawler.queue import health_check_source

    db = SessionLocal()
    registry = RegistryService(db)
    try:
        probes = 0
        for source in registry.list_queueable_sources():
            if source.health_status == "unavailable":
                health_check_source.apply_async(args=[source.id], queue="health")
                probes += 1
        log.info("health_sweep_done", probes=probes)
        return {"probes": probes}
    finally:
        db.close()
