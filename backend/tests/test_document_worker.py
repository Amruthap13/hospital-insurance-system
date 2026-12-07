"""Phase 5 document worker: bounded retry, idempotent reprocessing and honest status history.

Real FastAPI/SQLAlchemy models on in-memory SQLite; only OCR is replaced to inject failures.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import (
    DocumentClassification, DocumentExtraction, DocumentOCR, DocumentProcessingJob, DocumentProcessingStatus,
    DocumentStatus, DocumentStatusHistory,
)
from app.services import document_processing, document_worker
from tests.agent_support import add_document, build_scenario, db_session

MAX_ATTEMPTS = 3


@pytest.fixture()
def worker_env(client, tmp_path, monkeypatch):
    db, generator = db_session(client)
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(document_processing, "SessionLocal", factory)
    monkeypatch.setattr(document_worker, "SessionLocal", factory)
    settings = SimpleNamespace(storage_dir=str(tmp_path), document_processing_max_attempts=MAX_ATTEMPTS, document_processing_poll_seconds=0)
    monkeypatch.setattr(document_worker, "get_settings", lambda: settings)
    (tmp_path / "insurance-documents").mkdir()
    scenario = build_scenario(db, "worker")

    def new_document(status=DocumentStatus.UPLOADED, job_status=DocumentProcessingStatus.PENDING):
        document = add_document(db, scenario, document_type="HOSPITAL_BILL", status=status, job_status=job_status)
        (tmp_path / document.storage_key).write_bytes(b"%PDF-1.7\nsynthetic")
        job = db.scalar(select(DocumentProcessingJob).where(DocumentProcessingJob.document_id == document.id))
        if job is not None:
            job.attempts = 0
            db.commit()
        return document

    yield SimpleNamespace(db=db, tmp_path=tmp_path, new_document=new_document)
    generator.close()


def _fresh(db, model, document_id):
    db.expire_all()
    return db.scalars(select(model).where(model.document_id == document_id)).all()


def _job(db, document_id) -> DocumentProcessingJob:
    db.expire_all()
    return db.scalar(select(DocumentProcessingJob).where(DocumentProcessingJob.document_id == document_id))


def _make_due(db, document_id) -> None:
    job = _job(db, document_id)
    job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()


def _history(db, document_id) -> list[tuple[str | None, str]]:
    rows = _fresh(db, DocumentStatusHistory, document_id)
    return [(row.previous_status, row.new_status) for row in sorted(rows, key=lambda row: row.changed_at)]


def test_transient_failure_is_retried_then_succeeds_without_duplicate_results(worker_env, monkeypatch):
    db = worker_env.db
    document = worker_env.new_document()
    calls = {"n": 0}

    def flaky_ocr(path, mime_type):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("tesseract temporarily unavailable")
        return "Hospital bill\nBill amount: $120.50"

    monkeypatch.setattr(document_processing, "_ocr", flaky_ocr)

    assert document_worker.process_one() is True
    job = _job(db, document.id)
    assert job.status == DocumentProcessingStatus.PENDING, "a non-final failure must be retried"
    assert job.attempts == 1 and "temporarily unavailable" in job.last_error
    db.refresh(document)
    assert document.status == DocumentStatus.PROCESSING, "the document is not failed while retries remain"
    assert _fresh(db, DocumentOCR, document.id) == []

    _make_due(db, document.id)
    assert document_worker.process_one() is True
    job = _job(db, document.id)
    assert job.status == DocumentProcessingStatus.COMPLETED and job.attempts == 2 and job.last_error is None
    db.refresh(document)
    assert document.status == DocumentStatus.PROCESSED
    assert len(_fresh(db, DocumentOCR, document.id)) == 1
    assert len(_fresh(db, DocumentClassification, document.id)) == 1
    assert len(_fresh(db, DocumentExtraction, document.id)) == 1
    assert _history(db, document.id) == [(None, "UPLOADED"), ("UPLOADED", "PROCESSING"), ("PROCESSING", "PROCESSED")]


def test_retries_are_bounded_and_final_failure_is_recorded_once(worker_env, monkeypatch):
    db = worker_env.db
    document = worker_env.new_document()
    monkeypatch.setattr(document_processing, "_ocr", lambda path, mime_type: (_ for _ in ()).throw(OSError("OCR engine crashed")))

    for attempt in range(1, MAX_ATTEMPTS + 1):
        assert document_worker.process_one() is True
        job = _job(db, document.id)
        assert job.attempts == attempt
        if attempt < MAX_ATTEMPTS:
            assert job.status == DocumentProcessingStatus.PENDING
            _make_due(db, document.id)

    assert job.status == DocumentProcessingStatus.FAILED
    assert document_worker.process_one() is False, "an exhausted job is never claimed again"
    db.refresh(document)
    assert document.status == DocumentStatus.PROCESSING_FAILED
    ocr = _fresh(db, DocumentOCR, document.id)
    assert len(ocr) == 1 and "OCR engine crashed" in ocr[0].error
    assert _history(db, document.id) == [(None, "UPLOADED"), ("UPLOADED", "PROCESSING"), ("PROCESSING", "PROCESSING_FAILED")]


def test_unsafe_storage_path_fails_permanently_without_retry(worker_env):
    db = worker_env.db
    document = worker_env.new_document()
    document.storage_key = "../outside.pdf"
    db.commit()

    assert document_worker.process_one() is True
    job = _job(db, document.id)
    assert job.status == DocumentProcessingStatus.FAILED and job.attempts == 1
    db.refresh(document)
    assert document.status == DocumentStatus.PROCESSING_FAILED


def test_reprocessing_a_failed_document_replaces_previous_results(worker_env, monkeypatch):
    db = worker_env.db
    document = worker_env.new_document(job_status=None)
    monkeypatch.setattr(document_processing, "_ocr", lambda path, mime_type: (_ for _ in ()).throw(OSError("first run failed")))
    with pytest.raises(OSError):
        document_processing.process_document(str(document.id), str(worker_env.tmp_path))
    db.refresh(document)
    assert document.status == DocumentStatus.PROCESSING_FAILED

    monkeypatch.setattr(document_processing, "_ocr", lambda path, mime_type: "Prescription\nDosage: 1 tablet")
    document_processing.process_document(str(document.id), str(worker_env.tmp_path))
    db.refresh(document)
    assert document.status == DocumentStatus.PROCESSED
    ocr = _fresh(db, DocumentOCR, document.id)
    assert len(ocr) == 1 and ocr[0].error is None and "Dosage" in ocr[0].text
    assert _history(db, document.id)[-2:] == [("PROCESSING_FAILED", "PROCESSING"), ("PROCESSING", "PROCESSED")]


@pytest.mark.parametrize("status", [DocumentStatus.VERIFIED, DocumentStatus.REJECTED, DocumentStatus.RESUBMISSION_REQUIRED])
def test_processing_never_overwrites_a_human_review_decision(worker_env, monkeypatch, status):
    db = worker_env.db
    document = worker_env.new_document(status=status, job_status=None)
    before = _history(db, document.id)
    monkeypatch.setattr(document_processing, "_ocr", lambda path, mime_type: pytest.fail("a reviewed document must not be re-read"))
    document_processing.process_document(str(document.id), str(worker_env.tmp_path))
    db.refresh(document)
    assert document.status == status
    assert _history(db, document.id) == before


def test_a_job_abandoned_mid_processing_is_reclaimed_after_its_lease(worker_env, monkeypatch):
    """Phase 10: a worker stopped during a deploy used to leave its job PROCESSING forever."""
    document = worker_env.new_document(status=DocumentStatus.PROCESSING, job_status=DocumentProcessingStatus.PROCESSING)
    job = _job(worker_env.db, document.id)
    job.started_at = datetime.now(timezone.utc) - timedelta(seconds=30)
    worker_env.db.commit()
    monkeypatch.setattr(document_processing, "_ocr", lambda path, mime: "Hospital bill\nTotal: 100")
    assert document_worker.claim_job() is None  # still within the lease: another worker may be busy with it
    job = _job(worker_env.db, document.id)
    job.started_at = datetime.now(timezone.utc) - timedelta(seconds=document_worker.DEFAULT_LEASE_SECONDS + 5)
    worker_env.db.commit()
    assert document_worker.process_one() is True
    assert _job(worker_env.db, document.id).status == DocumentProcessingStatus.COMPLETED
    worker_env.db.expire_all()
    assert worker_env.db.get(type(document), document.id).status == DocumentStatus.PROCESSED
