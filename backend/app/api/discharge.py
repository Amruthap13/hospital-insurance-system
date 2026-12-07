"""Phase 9 discharge management endpoints.

Doctors (assigned to the patient) manage clinical readiness; administrators manage billing,
insurance review, administrative requirements, exceptions and the final discharge; patients
read their own discharge information. Every write is audited; no endpoint here is reachable
by an AI agent.
"""

from __future__ import annotations

import hashlib
import secrets
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.documents import SIGNATURES
from app.audit import record_audit
from app.auth import require_roles
from app.core.config import get_settings
from app.db.models import Admission, ClinicalNote, ClinicalNoteType, Document, DocumentStatus, Notification, Patient, User, UserRole
from app.db.session import get_db
from app.schemas import (
    BillingStatementCreateRequest, ClinicalNoteCreateRequest, DischargeCompleteRequest, DischargeExceptionRequest,
    DischargePolicyUpdateRequest, DischargeReadinessRequest, DischargeReadinessRevokeRequest, DischargeRequirementResolveRequest,
    NotificationResponse, PatientPaymentCreateRequest,
)
from app.services import discharge as service
from app.services.discharge import DischargeError, DischargeRules

router = APIRouter(prefix="/discharge", tags=["discharge management"])

SUMMARY_FOLDER = "discharge-summaries"
SUMMARY_TYPES = {"application/pdf", "image/jpeg", "image/png"}
MAX_SUMMARY_BYTES = 10 * 1024 * 1024


def _refuse(db: Session, exc: DischargeError) -> HTTPException:
    db.rollback()
    detail: Any = {"message": exc.message, "blockers": exc.blockers} if exc.blockers else exc.message
    return HTTPException(status_code=exc.status_code, detail=detail)


def _admission(db: Session, admission_id: UUID, *, lock: bool = False) -> Admission:
    """Load an admission. Writes lock its row, so concurrent discharge actions on one admission
    (bill versions, payments against the balance, readiness, completion) run one at a time."""
    query = select(Admission).where(Admission.id == admission_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    admission = db.scalar(query)
    if admission is None:
        raise HTTPException(status_code=404, detail="Admission not found")
    return admission


def _commit(db: Session, message: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=message) from None


def _clinician(db: Session, admission: Admission, user: User, request: Request) -> None:
    """Assigned doctors only; denied attempts are audited."""
    try:
        service.require_clinician(db, admission, user)
    except DischargeError as exc:
        db.rollback()
        record_audit(db, action="discharge_access_denied", entity_type="Admission", entity_id=admission.id, actor_user_id=user.id,
                     details={"reason": exc.message}, ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None


def _policy_view(db: Session) -> dict[str, Any]:
    rules, version = service.active_policy(db)
    return {"rules": rules.model_dump(mode="json"), "rules_version": version, "is_default": version == 0}


# ---------------------------------------------------------------- doctor
@router.get("/doctor/patients/{patient_id}/admissions")
def doctor_admissions(patient_id: UUID, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_roles(UserRole.DOCTOR))) -> list[dict[str, Any]]:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    admissions = db.scalars(select(Admission).where(Admission.patient_id == patient.id).order_by(Admission.admitted_at.desc())).all()
    doctor = db.scalar(select(service.Doctor).where(service.Doctor.user_id == user.id))
    if doctor is None or not service.is_assigned(db, doctor, patient.id):
        record_audit(db, action="discharge_access_denied", entity_type="Patient", entity_id=patient.id, actor_user_id=user.id,
                     details={"reason": "Patient is not assigned to this doctor"}, ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=403, detail="Patient is not assigned to this doctor")
    return [service.doctor_admission_view(db, item) for item in admissions]


@router.post("/doctor/admissions/{admission_id}/notes", status_code=status.HTTP_201_CREATED)
def add_note(admission_id: UUID, payload: ClinicalNoteCreateRequest, request: Request, db: Session = Depends(get_db),
             user: User = Depends(require_roles(UserRole.DOCTOR))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    _clinician(db, admission, user, request)
    try:
        service.add_clinical_note(db, admission, actor=user, note_type=payload.note_type, content=payload.content)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    db.commit()
    return service.doctor_admission_view(db, admission)


@router.post("/doctor/admissions/{admission_id}/summary-document", status_code=status.HTTP_201_CREATED)
def upload_summary(admission_id: UUID, request: Request, file: UploadFile = File(...), summary: str | None = Form(default=None, max_length=8000),
                   db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.DOCTOR))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    _clinician(db, admission, user, request)
    if file.content_type not in SUMMARY_TYPES:
        raise HTTPException(status_code=415, detail="Discharge summaries must be PDF, JPEG or PNG files")
    contents = file.file.read(MAX_SUMMARY_BYTES + 1)
    if not contents:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    if len(contents) > MAX_SUMMARY_BYTES:
        raise HTTPException(status_code=413, detail="Discharge summary must be 10 MB or smaller")
    if not contents.startswith(SIGNATURES[file.content_type]):  # the same content check as patient document uploads
        raise HTTPException(status_code=415, detail="The file content does not match its declared type")
    storage_key = f"{SUMMARY_FOLDER}/{secrets.token_hex(16)}{Path(file.filename or 'summary').suffix.lower()[:10]}"
    target = Path(get_settings().storage_dir) / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    document = Document(patient_id=admission.patient_id, uploaded_by_user_id=user.id, file_name=(file.filename or "discharge-summary")[:255],
                        storage_key=storage_key, mime_type=file.content_type, file_size=len(contents), content_hash=hashlib.sha256(contents).hexdigest(),
                        document_type=ClinicalNoteType.DISCHARGE_SUMMARY.value, status=DocumentStatus.UPLOADED)
    db.add(document)
    try:
        db.flush()
        text = (summary or "").strip() or f"Discharge summary document: {document.file_name}"
        service.add_clinical_note(db, admission, actor=user, note_type=ClinicalNoteType.DISCHARGE_SUMMARY, content=text, document=document)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    target.write_bytes(contents)
    try:
        db.commit()
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return service.doctor_admission_view(db, admission)


@router.post("/doctor/admissions/{admission_id}/ready")
def mark_ready(admission_id: UUID, payload: DischargeReadinessRequest, request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_roles(UserRole.DOCTOR))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    _clinician(db, admission, user, request)
    try:
        service.mark_clinically_ready(db, admission, actor=user, notes=payload.notes)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    db.commit()
    return service.doctor_admission_view(db, admission)


@router.post("/doctor/admissions/{admission_id}/revoke-readiness")
def revoke_ready(admission_id: UUID, payload: DischargeReadinessRevokeRequest, request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_roles(UserRole.DOCTOR))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    _clinician(db, admission, user, request)
    try:
        service.revoke_readiness(db, admission, actor=user, reason=payload.reason)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    db.commit()
    return service.doctor_admission_view(db, admission)


# ---------------------------------------------------------------- administrator
@router.get("/admin/queue")
def queue(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[dict[str, Any]]:
    return service.discharge_queue(db)


@router.get("/admin/history")
def history(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[dict[str, Any]]:
    return service.discharge_history(db)


@router.get("/admin/admissions/{admission_id}")
def admin_admission(admission_id: UUID, db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    return service.admin_admission_view(db, _admission(db, admission_id))


@router.post("/admin/admissions/{admission_id}/billing", status_code=status.HTTP_201_CREATED)
def add_billing(admission_id: UUID, payload: BillingStatementCreateRequest, db: Session = Depends(get_db),
                admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    try:
        service.record_billing_statement(db, admission, actor=admin, line_items=[item.model_dump() for item in payload.line_items], notes=payload.notes)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    _commit(db, "Another bill was recorded for this admission at the same time; reload and try again")
    return service.admin_admission_view(db, admission)


@router.post("/admin/admissions/{admission_id}/payments", status_code=status.HTTP_201_CREATED)
def add_payment(admission_id: UUID, payload: PatientPaymentCreateRequest, db: Session = Depends(get_db),
                admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    try:
        service.record_payment(db, admission, actor=admin, amount=payload.amount, method=payload.method, reference=payload.reference, notes=payload.notes)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    _commit(db, "The payment conflicted with a concurrent change; reload and try again")
    return service.admin_admission_view(db, admission)


@router.post("/admin/admissions/{admission_id}/requirements/{code}/resolve")
def resolve(admission_id: UUID, code: str, payload: DischargeRequirementResolveRequest, db: Session = Depends(get_db),
            admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    try:
        service.resolve_requirement(db, admission, actor=admin, code=code, notes=payload.notes)
    except DischargeError as exc:
        raise _refuse(db, exc) from None
    db.commit()
    return service.admin_admission_view(db, admission)


@router.post("/admin/admissions/{admission_id}/exceptions", status_code=status.HTTP_201_CREATED)
def add_exception(admission_id: UUID, payload: DischargeExceptionRequest, request: Request, db: Session = Depends(get_db),
                  admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    admission = _admission(db, admission_id, lock=True)
    try:
        service.authorize_exception(db, admission, actor=admin, code=payload.code, reason=payload.reason)
    except DischargeError as exc:
        db.rollback()
        record_audit(db, action="discharge_exception_refused", entity_type="Admission", entity_id=admission.id, actor_user_id=admin.id,
                     details={"code": payload.code, "reason": exc.message}, ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    db.commit()
    return service.admin_admission_view(db, admission)


@router.post("/admin/admissions/{admission_id}/complete")
def complete(admission_id: UUID, payload: DischargeCompleteRequest, request: Request, db: Session = Depends(get_db),
             admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    _admission(db, admission_id)
    try:
        service.complete_discharge(db, admission_id, actor=admin, administrative_notes=payload.administrative_notes)
        db.commit()
    except DischargeError as exc:
        db.rollback()
        if exc.blockers:
            record_audit(db, action="discharge_refused", entity_type="Admission", entity_id=admission_id, actor_user_id=admin.id,
                         details={"codes": [item["code"] for item in exc.blockers]}, ip_address=request.client.host if request.client else None)
            db.commit()
        raise HTTPException(status_code=exc.status_code, detail={"message": exc.message, "blockers": exc.blockers} if exc.blockers else exc.message) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={"message": "This admission was discharged concurrently",
                                                     "blockers": [{"code": "ALREADY_DISCHARGED", "message": "A discharge record already exists."}]}) from None
    return service.admin_admission_view(db, _admission(db, admission_id))


@router.get("/policy")
def get_policy(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    return _policy_view(db)


@router.put("/policy")
def put_policy(payload: DischargePolicyUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, Any]:
    try:
        rules = DischargeRules.model_validate(payload.rules)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=[{"msg": f"{'.'.join(str(part) for part in error['loc']) or 'rules'}: {error['msg']}"} for error in exc.errors()]) from None
    service.update_policy(db, rules, actor=admin)
    db.commit()
    return _policy_view(db)


# ---------------------------------------------------------------- shared
@router.get("/notifications", response_model=list[NotificationResponse])
def staff_notifications(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR))) -> list[Notification]:
    return list(db.scalars(select(Notification).where(Notification.user_id == user.id, Notification.notification_type == service.NOTIFICATION_TYPE)
                           .order_by(Notification.created_at.desc()).limit(50)).all())


@router.get("/patient/me")
def my_discharge(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[dict[str, Any]]:
    patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient profile not found")
    admissions = db.scalars(select(Admission).where(Admission.patient_id == patient.id).order_by(Admission.admitted_at.desc())).all()
    return [service.patient_admission_view(db, item) for item in admissions]


@router.get("/documents/{document_id}/download")
def download_summary(document_id: UUID, request: Request, db: Session = Depends(get_db),
                     user: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR, UserRole.PATIENT))) -> FileResponse:
    """Discharge summary files only: the owning patient, an assigned doctor or an administrator."""
    note = db.scalar(select(ClinicalNote).where(ClinicalNote.document_id == document_id, ClinicalNote.note_type == ClinicalNoteType.DISCHARGE_SUMMARY.value))
    document = db.get(Document, document_id)
    if note is None or document is None:
        raise HTTPException(status_code=404, detail="Discharge summary not found")
    allowed = user.role == UserRole.ADMIN
    if user.role == UserRole.PATIENT:
        allowed = user.patient is not None and user.patient.id == document.patient_id
    if user.role == UserRole.DOCTOR:
        doctor = db.scalar(select(service.Doctor).where(service.Doctor.user_id == user.id))
        allowed = doctor is not None and service.is_assigned(db, doctor, document.patient_id)
    if not allowed:
        record_audit(db, action="discharge_access_denied", entity_type="Document", entity_id=document.id, actor_user_id=user.id,
                     details={"reason": "discharge summary download"}, ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=403, detail="Discharge summary access denied")
    root = (Path(get_settings().storage_dir) / SUMMARY_FOLDER).resolve()
    path = (Path(get_settings().storage_dir) / document.storage_key).resolve()
    if path.parent != root or path.is_symlink() or not path.is_file():
        raise HTTPException(status_code=404, detail="Stored discharge summary not found")
    return FileResponse(path, media_type=document.mime_type, filename=document.file_name)
