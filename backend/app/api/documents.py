from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import require_roles
from app.core.config import get_settings
from app.db.models import Document, DocumentProcessingJob, DocumentRequirement, DocumentStatus, DocumentStatusHistory, InsuranceApplication, User, UserRole, utcnow
from app.db.session import get_db
from app.services.simulated_insurer import latest_decision, outstanding_requests
from app.schemas import DocumentDetailResponse, DocumentHistoryResponse, DocumentResponse, DocumentReviewRequest

router = APIRouter(prefix="/documents", tags=["insurance documents"])
SIGNATURES = {"application/pdf": (b"%PDF-",), "image/jpeg": (b"\xff\xd8\xff",), "image/png": (b"\x89PNG\r\n\x1a\n",)}


def _detail(document: Document) -> DocumentDetailResponse:
    return DocumentDetailResponse(id=document.id, patient_id=document.patient_id, file_name=document.file_name, mime_type=document.mime_type, status=document.status, uploaded_at=document.uploaded_at, file_size=document.file_size, content_hash=document.content_hash, document_type=document.document_type, application_id=document.application_id, resubmission_of_id=document.resubmission_of_id, ocr_text=document.ocr_result.text if document.ocr_result else None, ocr_error=document.ocr_result.error if document.ocr_result else None, classification={"document_type": document.classification.document_type, "confidence": document.classification.confidence, "method": document.classification.method, "needs_review": document.classification.needs_review} if document.classification else None, extraction={"fields": document.extraction.fields, "missing_fields": document.extraction.missing_fields, "uncertain_fields": document.extraction.uncertain_fields, "method": document.extraction.method} if document.extraction else None, history=[DocumentHistoryResponse.model_validate(item, from_attributes=True) for item in document.status_history])


def _owned(db: Session, document_id: UUID, user: User) -> Document:
    document = db.get(Document, document_id)
    if document is None: raise HTTPException(404, "Document not found")
    if user.role == UserRole.PATIENT and (user.patient is None or document.patient_id != user.patient.id): raise HTTPException(403, "Document access denied")
    return document


def _next_upload_time(db: Session, application_id: UUID) -> datetime:
    """The upload time, never earlier than the application's previous upload.

    The insurer evaluates the latest verified document of each type and accepts only a newer one as the answer
    to an information request, so upload order must survive wall-clock corrections. Phase 10: a clock step of a
    few seconds stamped a corrected bill before the bill it replaced, leaving the insurer's request unresolved.
    """
    now = utcnow()
    previous = db.scalar(select(func.max(Document.uploaded_at)).where(Document.application_id == application_id))
    if previous is not None:
        previous = previous if previous.tzinfo else previous.replace(tzinfo=timezone.utc)
        if previous >= now:
            return previous + timedelta(microseconds=1)
    return now


@router.post("/patient/applications/{application_id}", response_model=DocumentDetailResponse, status_code=status.HTTP_201_CREATED)
def upload_insurance_document(application_id: UUID, file: UploadFile = File(...), document_type: str = Form(...), requirement_id: UUID | None = Form(default=None), resubmission_of_id: UUID | None = Form(default=None), db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> DocumentDetailResponse:
    if user.patient is None: raise HTTPException(404, "Patient profile not found")
    application = db.get(InsuranceApplication, application_id)
    if application is None or application.patient_id != user.patient.id: raise HTTPException(403, "Application access denied")
    if requirement_id is not None:
        requirement = db.get(DocumentRequirement, requirement_id)
        if requirement is None or requirement.policy_version_id != application.policy_version_id: raise HTTPException(400, "Document requirement does not belong to the application policy")
    prior = None
    if resubmission_of_id is not None:
        prior = db.get(Document, resubmission_of_id)
        if prior is None or prior.patient_id != user.patient.id or prior.application_id != application.id: raise HTTPException(400, "Resubmission must reference a document from the same patient and application")
        insurer_requested = {item.get("document_id") for item in outstanding_requests(application, latest_decision(db, application.id)) if not item["resolved"]}
        if prior.status not in {DocumentStatus.REJECTED, DocumentStatus.RESUBMISSION_REQUIRED} and str(prior.id) not in insurer_requested:
            raise HTTPException(400, "Only rejected documents or documents the insurer asked to replace can be resubmitted")
    mime = file.content_type or ""
    if mime not in SIGNATURES: raise HTTPException(415, "Only PDF, JPEG, and PNG files are permitted")
    max_bytes = get_settings().document_max_upload_bytes
    contents = file.file.read(max_bytes + 1)
    if len(contents) > max_bytes: raise HTTPException(413, "Document exceeds the configured upload limit")
    if not any(contents.startswith(signature) for signature in SIGNATURES[mime]): raise HTTPException(415, "File signature does not match its declared type")
    digest = sha256(contents).hexdigest()
    duplicate = db.scalar(select(Document).where(Document.patient_id == user.patient.id, Document.application_id == application.id, Document.content_hash == digest))
    if duplicate is not None: raise HTTPException(409, "This document has already been uploaded")
    root = Path(get_settings().storage_dir).resolve() / "insurance-documents"
    root.mkdir(parents=True, exist_ok=True)
    key = f"insurance-documents/{secrets.token_hex(32)}"
    target = (Path(get_settings().storage_dir).resolve() / key).resolve()
    if target.parent != root or target.exists() or target.is_symlink(): raise HTTPException(500, "Unable to allocate secure storage")
    with target.open("xb") as output:
        output.write(contents)
    document = Document(patient_id=user.patient.id, application_id=application.id, document_requirement_id=requirement_id, uploaded_by_user_id=user.id, file_name=Path(file.filename or "document").name[:255], storage_key=key, mime_type=mime, file_size=len(contents), content_hash=digest, document_type=document_type, resubmission_of_id=prior.id if prior else None, status=DocumentStatus.UPLOADED,
                        uploaded_at=_next_upload_time(db, application.id))
    db.add(document)
    try:
        db.flush(); db.add(DocumentStatusHistory(document_id=document.id, previous_status=None, new_status=DocumentStatus.UPLOADED, changed_by_user_id=user.id, reason="Uploaded")); db.add(DocumentProcessingJob(document_id=document.id)); db.commit(); db.refresh(document)
    except IntegrityError:
        db.rollback(); target.unlink(missing_ok=True); raise HTTPException(409, "Duplicate document") from None
    return _detail(document)


@router.get("/mine", response_model=list[DocumentDetailResponse])
def list_my_documents(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[DocumentDetailResponse]:
    if user.patient is None: raise HTTPException(404, "Patient profile not found")
    return [_detail(item) for item in db.scalars(select(Document).where(Document.patient_id == user.patient.id, Document.application_id.is_not(None)).order_by(Document.uploaded_at.desc())).all()]


@router.get("/queue", response_model=list[DocumentDetailResponse])
def verification_queue(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[DocumentDetailResponse]:
    return [_detail(item) for item in db.scalars(select(Document).where(Document.application_id.is_not(None), Document.status.in_([DocumentStatus.PROCESSED, DocumentStatus.RESUBMISSION_REQUIRED, DocumentStatus.PROCESSING_FAILED])).order_by(Document.uploaded_at)).all()]


@router.get("/{document_id}", response_model=DocumentDetailResponse)
def get_document(document_id: UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> DocumentDetailResponse:
    return _detail(_owned(db, document_id, user))


@router.get("/{document_id}/download")
def download_document(document_id: UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> FileResponse:
    document = _owned(db, document_id, user); path = (Path(get_settings().storage_dir) / document.storage_key).resolve(); root = Path(get_settings().storage_dir).resolve() / "insurance-documents"
    if path.parent != root or path.is_symlink() or not path.is_file(): raise HTTPException(404, "Stored document not found")
    return FileResponse(path, media_type=document.mime_type, filename=document.file_name)


@router.patch("/{document_id}/review", response_model=DocumentDetailResponse)
def review_document(document_id: UUID, payload: DocumentReviewRequest, db: Session = Depends(get_db), reviewer: User = Depends(require_roles(UserRole.ADMIN))) -> DocumentDetailResponse:
    document = db.get(Document, document_id)
    if document is None: raise HTTPException(404, "Document not found")
    if payload.status not in {DocumentStatus.VERIFIED, DocumentStatus.REJECTED, DocumentStatus.RESUBMISSION_REQUIRED}: raise HTTPException(400, "Review status must be VERIFIED, REJECTED, or RESUBMISSION_REQUIRED")
    if payload.status != DocumentStatus.VERIFIED and not payload.reason: raise HTTPException(422, "A rejection or resubmission reason is required")
    previous = document.status; document.status = payload.status
    from app.db.models import DocumentReview, ReviewStatus
    db.add(DocumentReview(document_id=document.id, reviewer_id=reviewer.id, status=ReviewStatus.APPROVED if payload.status == DocumentStatus.VERIFIED else ReviewStatus.REJECTED, notes=payload.reason))
    db.add(DocumentStatusHistory(document_id=document.id, previous_status=previous, new_status=payload.status, changed_by_user_id=reviewer.id, reason=payload.reason)); db.commit(); db.refresh(document)
    return _detail(document)
