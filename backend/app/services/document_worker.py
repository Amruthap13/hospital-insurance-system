"""Durable PostgreSQL-backed worker for insurance document processing."""

from datetime import datetime, timedelta, timezone
import logging
import signal
import tempfile
import time
import uuid
from pathlib import Path

from sqlalchemy import and_, or_, select

from app.core.config import get_settings
from app.db.models import Document, DocumentProcessingJob, DocumentProcessingStatus
from app.db.session import SessionLocal
from app.services.document_processing import PermanentProcessingError, process_document

logger = logging.getLogger(__name__)
HEARTBEAT_FILE = Path(tempfile.gettempdir()) / "document-worker.heartbeat"  # read by the container health check
DEFAULT_LEASE_SECONDS = 600


def claim_job() -> tuple[uuid.UUID, uuid.UUID, int] | None:
    now = datetime.now(timezone.utc)
    lease = timedelta(seconds=getattr(get_settings(), "document_processing_lease_seconds", DEFAULT_LEASE_SECONDS))
    with SessionLocal.begin() as db:
        job = db.scalar(
            select(DocumentProcessingJob)
            .where(or_(
                and_(DocumentProcessingJob.status == DocumentProcessingStatus.PENDING, DocumentProcessingJob.available_at <= now),
                # A worker that was stopped mid-job (deploy, crash) leaves it PROCESSING: reclaim it after the lease.
                and_(DocumentProcessingJob.status == DocumentProcessingStatus.PROCESSING, DocumentProcessingJob.started_at < now - lease),
            ))
            .order_by(DocumentProcessingJob.available_at)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status = DocumentProcessingStatus.PROCESSING
        job.started_at = datetime.now(timezone.utc)
        job.attempts += 1
        document = db.get(Document, job.document_id)
        if document is None:
            job.status = DocumentProcessingStatus.FAILED
            job.last_error = "Document no longer exists"
            return None
        return job.id, document.id, job.attempts


def process_one() -> bool:
    claimed = claim_job()
    if claimed is None:
        return False
    job_id, document_id, attempts = claimed
    max_attempts = get_settings().document_processing_max_attempts
    try:
        process_document(document_id, get_settings().storage_dir, final_attempt=attempts >= max_attempts)
        with SessionLocal.begin() as db:
            job = db.get(DocumentProcessingJob, job_id)
            if job is not None:
                job.status = DocumentProcessingStatus.COMPLETED
                job.completed_at = datetime.now(timezone.utc)
                job.last_error = None
    except Exception as exc:
        logger.warning("document_processing_failed", extra={"job_id": job_id, "attempt": attempts}, exc_info=True)
        with SessionLocal.begin() as db:
            job = db.get(DocumentProcessingJob, job_id)
            if job is not None:
                if job.attempts < max_attempts and not isinstance(exc, PermanentProcessingError):
                    job.status = DocumentProcessingStatus.PENDING
                    job.available_at = datetime.now(timezone.utc) + timedelta(seconds=2 ** min(job.attempts, 6))
                else:
                    job.status = DocumentProcessingStatus.FAILED
                job.last_error = str(exc)[:2000]
    return True


class _Stop:
    requested = False


def _request_stop(signum, _frame) -> None:
    logger.info("document_worker_stopping", extra={"signal": signum})
    _Stop.requested = True


def run_worker() -> None:
    """Poll for jobs until SIGTERM/SIGINT; the job in progress is finished before exiting."""
    from app.core.logging import configure_logging

    settings = get_settings()
    configure_logging(settings.log_level)
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    logger.info("document_worker_started")
    failures = 0
    while not _Stop.requested:
        HEARTBEAT_FILE.write_text(datetime.now(timezone.utc).isoformat())
        try:
            worked = process_one()
            failures = 0
        except Exception:  # e.g. the database is briefly unavailable: back off instead of crashing
            failures += 1
            logger.exception("document_worker_poll_failed", extra={"attempt": failures})
            time.sleep(min(60, 2 ** failures))
            continue
        if not worked:
            time.sleep(settings.document_processing_poll_seconds)
    logger.info("document_worker_stopped")


if __name__ == "__main__":
    run_worker()
