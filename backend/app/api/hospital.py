"""Authorized hospital management and clinical workflow endpoints."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.auth import create_activation_token, hash_password, require_roles, revoke_user_sessions
from app.core.config import get_settings
from app.db.models import (
    Admission, AdmissionStatus, ApplicationStatus, AuditLog, Department, Doctor, DoctorPatientAssignment, Document, InsuranceApplication,
    DocumentStatus, Discharge, DischargeStatus, Notification, Patient, Treatment,
    TreatmentStatus, TreatmentStatusHistory, User, UserRole,
)
from app.db.session import get_db
from app.services import discharge as discharge_service
from app.schemas import (
    AccountStatusRequest, AdmissionCreateRequest, AdmissionResponse, AssignmentRequest,
    AssignmentResponse, DepartmentCreateRequest, DepartmentResponse, DepartmentUpdateRequest,
    ActivationTokenResponse, DischargeRequest, DoctorCreateRequest, DoctorCreateResponse, DoctorResponse, DoctorUpdateRequest,
    DocumentResponse, NotificationResponse, PatientListItem, PatientResponse,
    PatientUpdateRequest, TreatmentCreateRequest, TreatmentResponse, TreatmentStatusRequest,
    TreatmentUpdateRequest,
)

router = APIRouter(tags=["hospital management"])


@router.get("/admin/dashboard")
def admin_dashboard(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> dict:
    """Live operational totals and a small, authorized list for the administrator dashboard."""
    total_patients = db.scalar(select(func.count(Patient.id))) or 0
    active_patients = db.scalar(select(func.count(func.distinct(Admission.patient_id))).where(
        Admission.status == AdmissionStatus.ADMITTED
    )) or 0
    pending_approvals = db.scalar(select(func.count(InsuranceApplication.id)).where(
        InsuranceApplication.status.in_([ApplicationStatus.SUBMITTED, ApplicationStatus.UNDER_REVIEW])
    )) or 0
    pending_documents = db.scalar(select(func.count(Document.id)).where(
        Document.status.in_([DocumentStatus.PROCESSED, DocumentStatus.PROCESSING_FAILED])
    )) or 0
    from app.services.discharge import discharge_queue
    queue = discharge_queue(db)
    ready_for_discharge = len({item["patient_id"] for item in queue if item["clinically_ready"]})
    recent = db.scalars(select(Patient).join(Patient.user).order_by(User.created_at.desc()).limit(5)).all()
    return {
        "total_patients": total_patients,
        "active_patients": active_patients,
        "pending_insurance_approvals": pending_approvals,
        "documents_awaiting_verification": pending_documents,
        "patients_awaiting_discharge": ready_for_discharge,
        "recent_patients": [{
            "patient_id": item.id,
            "medical_record_number": item.medical_record_number,
            "first_name": item.user.first_name,
            "last_name": item.user.last_name,
            "registered_at": item.user.created_at,
        } for item in recent],
    }


@router.get("/admin/audit-logs")
def admin_audit_logs(
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    action: str | None = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[dict]:
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if action:
        query = query.where(AuditLog.action == action.strip())
    records = db.scalars(query.offset(offset).limit(limit)).all()
    return [{
        "id": item.id,
        "actor_user_id": item.actor_user_id,
        "actor_name": f"{item.actor.first_name} {item.actor.last_name}" if item.actor else "System",
        "action": item.action,
        "entity_type": item.entity_type,
        "entity_id": item.entity_id,
        "details": item.details,
        "ip_address": item.ip_address,
        "created_at": item.created_at,
    } for item in records]


def _name(user: User | None) -> str | None:
    return f"{user.first_name} {user.last_name}" if user else None


def _patient(db: Session, patient_id: UUID) -> Patient:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


def _doctor_for_user(db: Session, user: User) -> Doctor:
    doctor = db.scalar(select(Doctor).where(Doctor.user_id == user.id))
    if doctor is None:
        raise HTTPException(status_code=404, detail="Doctor profile not found")
    return doctor


def _require_assignment(db: Session, doctor: Doctor, patient_id: UUID) -> DoctorPatientAssignment:
    assignment = db.scalar(select(DoctorPatientAssignment).where(
        DoctorPatientAssignment.doctor_id == doctor.id,
        DoctorPatientAssignment.patient_id == patient_id,
        DoctorPatientAssignment.active.is_(True),
    ))
    if assignment is None:
        raise HTTPException(status_code=403, detail="Patient is not assigned to this doctor")
    return assignment


def _patient_item(patient: Patient) -> PatientListItem:
    return PatientListItem.model_validate({
        **PatientResponse.model_validate(patient).model_dump(),
        "first_name": patient.user.first_name,
        "last_name": patient.user.last_name,
        "email": patient.user.email,
        "is_active": patient.user.is_active,
    })


def _admission_response(admission: Admission) -> AdmissionResponse:
    doctor_name = _name(admission.admitting_doctor.user) if admission.admitting_doctor else None
    return AdmissionResponse.model_validate({
        **admission.__dict__,
        "patient_name": _name(admission.patient.user),
        "doctor_name": doctor_name,
    })


def _doctor_response(doctor: Doctor) -> DoctorResponse:
    return DoctorResponse.model_validate({
        **doctor.__dict__,
        "first_name": doctor.user.first_name,
        "last_name": doctor.user.last_name,
        "email": doctor.user.email,
        "is_active": doctor.user.is_active,
        "department_name": doctor.department.name if doctor.department else None,
    })


def _notify(db: Session, *, user_id: UUID, patient_id: UUID, title: str, body: str, notification_type: str) -> None:
    db.add(Notification(user_id=user_id, patient_id=patient_id, title=title, body=body, notification_type=notification_type))


@router.get("/admin/patients", response_model=list[PatientListItem])
def list_patients(
    search: str | None = Query(default=None, max_length=120),
    is_active: bool | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[PatientListItem]:
    query = select(Patient).join(Patient.user).order_by(User.created_at.desc())
    if search:
        term = f"%{search.strip()}%"
        query = query.where(or_(User.first_name.ilike(term), User.last_name.ilike(term), User.email.ilike(term), Patient.medical_record_number.ilike(term)))
    if is_active is not None:
        query = query.where(User.is_active.is_(is_active))
    return [_patient_item(patient) for patient in db.scalars(query).all()]


@router.patch("/admin/patients/{patient_id}", response_model=PatientListItem)
def update_patient(
    patient_id: UUID,
    payload: PatientUpdateRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(UserRole.ADMIN)),
) -> PatientListItem:
    patient = _patient(db, patient_id)
    values = payload.model_dump(exclude_unset=True)
    for field in ("first_name", "last_name"):
        if field in values:
            setattr(patient.user, field, values.pop(field))
    for field, value in values.items():
        setattr(patient, field, value)
    record_audit(db, action="patient_updated", entity_type="Patient", entity_id=patient.id, actor_user_id=admin.id)
    db.commit(); db.refresh(patient)
    return _patient_item(patient)


@router.patch("/admin/patients/{patient_id}/account", response_model=PatientListItem)
def set_patient_account(
    patient_id: UUID,
    payload: AccountStatusRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(UserRole.ADMIN)),
) -> PatientListItem:
    patient = _patient(db, patient_id)
    patient.user.is_active = payload.is_active
    if not payload.is_active:
        revoke_user_sessions(db, patient.user_id)  # otherwise old tokens would work again after reactivation
    record_audit(db, action="patient_account_activated" if payload.is_active else "patient_account_deactivated", entity_type="Patient", entity_id=patient.id, actor_user_id=admin.id)
    db.commit(); db.refresh(patient)
    return _patient_item(patient)


@router.post("/admin/doctors", response_model=DoctorCreateResponse, status_code=status.HTTP_201_CREATED)
def register_doctor(
    payload: DoctorCreateRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(UserRole.ADMIN)),
) -> DoctorCreateResponse:
    existing_email = db.scalar(select(User).where(User.email == payload.email.lower()))
    if existing_email is not None:
        raise HTTPException(status_code=409, detail="Email already exists")
    existing_license = db.scalar(select(Doctor).where(Doctor.license_number == payload.license_number))
    if existing_license is not None:
        raise HTTPException(status_code=409, detail="License number already exists")
    if payload.department_id is not None and db.get(Department, payload.department_id) is None:
        raise HTTPException(status_code=404, detail="Department not found")
    user = User(email=payload.email.lower(), password_hash=hash_password(secrets.token_urlsafe(32)), role=UserRole.DOCTOR, first_name=payload.first_name, last_name=payload.last_name, is_active=False)
    activation_token = create_activation_token(user)  # returned once, like patient registration
    doctor = Doctor(user=user, license_number=payload.license_number, specialty=payload.specialty, department_id=payload.department_id)
    db.add(doctor)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email or license number already exists") from None
    record_audit(db, action="doctor_account_created", entity_type="Doctor", entity_id=doctor.id, actor_user_id=admin.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(status_code=409, detail="Email or license number already exists") from None
    db.refresh(doctor)
    return DoctorCreateResponse.model_validate({**_doctor_response(doctor).model_dump(), "activation_token": activation_token})


@router.get("/admin/doctors", response_model=list[DoctorResponse])
def list_doctors(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[DoctorResponse]:
    return [_doctor_response(doctor) for doctor in db.scalars(select(Doctor).join(Doctor.user).order_by(User.created_at.desc())).all()]


@router.patch("/admin/doctors/{doctor_id}", response_model=DoctorResponse)
def update_doctor(doctor_id: UUID, payload: DoctorUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> DoctorResponse:
    doctor = db.get(Doctor, doctor_id)
    if doctor is None: raise HTTPException(status_code=404, detail="Doctor not found")
    for field, value in payload.model_dump(exclude_unset=True).items(): setattr(doctor, field, value)
    record_audit(db, action="doctor_updated", entity_type="Doctor", entity_id=doctor.id, actor_user_id=admin.id)
    db.commit(); db.refresh(doctor)
    return _doctor_response(doctor)


@router.patch("/admin/doctors/{doctor_id}/account", response_model=DoctorResponse)
def set_doctor_account(doctor_id: UUID, payload: AccountStatusRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> DoctorResponse:
    doctor = db.get(Doctor, doctor_id)
    if doctor is None: raise HTTPException(status_code=404, detail="Doctor not found")
    doctor.user.is_active = payload.is_active
    if not payload.is_active:
        revoke_user_sessions(db, doctor.user_id)
    record_audit(db, action="doctor_account_activated" if payload.is_active else "doctor_account_deactivated", entity_type="Doctor", entity_id=doctor.id, actor_user_id=admin.id)
    db.commit(); db.refresh(doctor)
    return _doctor_response(doctor)


def _reissue_activation(db: Session, user: User, *, admin: User, entity_type: str, entity_id: UUID) -> ActivationTokenResponse:
    token = create_activation_token(user)  # replaces any earlier unused token
    record_audit(db, action="activation_token_issued", entity_type=entity_type, entity_id=entity_id, actor_user_id=admin.id, details={"user_id": str(user.id)})
    db.commit()
    return ActivationTokenResponse(activation_token=token, expires_at=user.activation_expires_at)


@router.post("/admin/patients/{patient_id}/activation-token", response_model=ActivationTokenResponse, status_code=status.HTTP_201_CREATED)
def reissue_patient_activation(patient_id: UUID, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> ActivationTokenResponse:
    """Issue a new one-time activation (or password reset) token, e.g. when the first one expired."""
    patient = _patient(db, patient_id)
    return _reissue_activation(db, patient.user, admin=admin, entity_type="Patient", entity_id=patient.id)


@router.post("/admin/doctors/{doctor_id}/activation-token", response_model=ActivationTokenResponse, status_code=status.HTTP_201_CREATED)
def reissue_doctor_activation(doctor_id: UUID, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> ActivationTokenResponse:
    doctor = db.get(Doctor, doctor_id)
    if doctor is None: raise HTTPException(status_code=404, detail="Doctor not found")
    return _reissue_activation(db, doctor.user, admin=admin, entity_type="Doctor", entity_id=doctor.id)


@router.get("/admin/departments", response_model=list[DepartmentResponse])
def list_departments(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR))) -> list[DepartmentResponse]:
    return list(db.scalars(select(Department).order_by(Department.name)).all())


@router.post("/admin/departments", response_model=DepartmentResponse, status_code=status.HTTP_201_CREATED)
def create_department(payload: DepartmentCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> DepartmentResponse:
    department = Department(**payload.model_dump()); db.add(department)
    try: db.commit()
    except IntegrityError: db.rollback(); raise HTTPException(status_code=409, detail="Department name already exists") from None
    db.refresh(department); record_audit(db, action="department_created", entity_type="Department", entity_id=department.id, actor_user_id=admin.id); db.commit()
    return department


@router.patch("/admin/departments/{department_id}", response_model=DepartmentResponse)
def update_department(department_id: UUID, payload: DepartmentUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> DepartmentResponse:
    department = db.get(Department, department_id)
    if department is None: raise HTTPException(status_code=404, detail="Department not found")
    for field, value in payload.model_dump(exclude_unset=True).items(): setattr(department, field, value)
    record_audit(db, action="department_updated", entity_type="Department", entity_id=department.id, actor_user_id=admin.id); db.commit(); db.refresh(department)
    return department


@router.post("/admin/assignments", response_model=AssignmentResponse, status_code=status.HTTP_201_CREATED)
def assign_doctor(payload: AssignmentRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> AssignmentResponse:
    patient = _patient(db, payload.patient_id); doctor = db.get(Doctor, payload.doctor_id)
    if doctor is None: raise HTTPException(status_code=404, detail="Doctor not found")
    if not doctor.user.is_active: raise HTTPException(status_code=400, detail="Doctor account is inactive")
    existing = db.scalar(select(DoctorPatientAssignment).where(DoctorPatientAssignment.doctor_id == doctor.id, DoctorPatientAssignment.patient_id == patient.id, DoctorPatientAssignment.active.is_(True)))
    if existing: raise HTTPException(status_code=409, detail="Doctor is already assigned to this patient")
    assignment = DoctorPatientAssignment(doctor_id=doctor.id, patient_id=patient.id, assigned_by_user_id=admin.id); db.add(assignment)
    _notify(db, user_id=patient.user_id, patient_id=patient.id, title="Care team updated", body=f"Dr. {_name(doctor.user)} has been assigned to your care.", notification_type="ASSIGNMENT")
    record_audit(db, action="doctor_patient_assigned", entity_type="DoctorPatientAssignment", actor_user_id=admin.id, details={"doctor_id": str(doctor.id), "patient_id": str(patient.id)})
    try: db.commit()
    except IntegrityError: db.rollback(); raise HTTPException(status_code=409, detail="Active assignment already exists") from None
    db.refresh(assignment)
    return AssignmentResponse.model_validate({**assignment.__dict__, "doctor_name": _name(doctor.user), "patient_name": _name(patient.user)})


@router.delete("/admin/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def unassign_doctor(assignment_id: UUID, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> None:
    assignment = db.get(DoctorPatientAssignment, assignment_id)
    if assignment is None: raise HTTPException(status_code=404, detail="Assignment not found")
    assignment.active = False; assignment.unassigned_at = datetime.now(timezone.utc)
    record_audit(db, action="doctor_patient_unassigned", entity_type="DoctorPatientAssignment", entity_id=assignment.id, actor_user_id=admin.id); db.commit()


@router.get("/admin/admissions", response_model=list[AdmissionResponse])
def list_admissions(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[AdmissionResponse]:
    return [_admission_response(item) for item in db.scalars(select(Admission).order_by(Admission.admitted_at.desc())).all()]


@router.post("/admin/admissions", response_model=AdmissionResponse, status_code=status.HTTP_201_CREATED)
def create_admission(payload: AdmissionCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> AdmissionResponse:
    patient = _patient(db, payload.patient_id)
    doctor = db.get(Doctor, payload.admitting_doctor_id) if payload.admitting_doctor_id else None
    if payload.admitting_doctor_id and doctor is None: raise HTTPException(status_code=404, detail="Admitting doctor not found")
    admission = Admission(patient_id=patient.id, admitting_doctor_id=doctor.id if doctor else None, reason=payload.reason); db.add(admission); db.flush()
    _notify(db, user_id=patient.user_id, patient_id=patient.id, title="Admission created", body="A new hospital admission has been created for your record.", notification_type="ADMISSION")
    record_audit(db, action="admission_created", entity_type="Admission", entity_id=admission.id, actor_user_id=admin.id); db.commit(); db.refresh(admission)
    return _admission_response(admission)


def _accessible_patient(user: User, patient: Patient, db: Session) -> None:
    if user.role == UserRole.PATIENT and patient.user_id != user.id: raise HTTPException(status_code=403, detail="Patient record access denied")
    if user.role == UserRole.DOCTOR: _require_assignment(db, _doctor_for_user(db, user), patient.id)


@router.get("/doctor/patients", response_model=list[PatientListItem])
def assigned_patients(db: Session = Depends(get_db), doctor_user: User = Depends(require_roles(UserRole.DOCTOR))) -> list[PatientListItem]:
    doctor = _doctor_for_user(db, doctor_user)
    patients = db.scalars(select(Patient).join(DoctorPatientAssignment).join(Patient.user).where(DoctorPatientAssignment.doctor_id == doctor.id, DoctorPatientAssignment.active.is_(True)).order_by(User.created_at.desc())).all()
    return [_patient_item(patient) for patient in patients]


@router.get("/doctor/patients/{patient_id}/admissions", response_model=list[AdmissionResponse])
def doctor_admissions(patient_id: UUID, db: Session = Depends(get_db), doctor_user: User = Depends(require_roles(UserRole.DOCTOR))) -> list[AdmissionResponse]:
    patient = _patient(db, patient_id); _require_assignment(db, _doctor_for_user(db, doctor_user), patient.id)
    return [_admission_response(item) for item in db.scalars(select(Admission).where(Admission.patient_id == patient.id).order_by(Admission.admitted_at.desc())).all()]


@router.get("/patient/me/admissions", response_model=list[AdmissionResponse])
def patient_admissions(db: Session = Depends(get_db), patient_user: User = Depends(require_roles(UserRole.PATIENT))) -> list[AdmissionResponse]:
    patient = db.scalar(select(Patient).where(Patient.user_id == patient_user.id))
    if patient is None: raise HTTPException(status_code=404, detail="Patient profile not found")
    return [_admission_response(item) for item in db.scalars(select(Admission).where(Admission.patient_id == patient.id).order_by(Admission.admitted_at.desc())).all()]


@router.get("/clinical/patients/{patient_id}/treatments", response_model=list[TreatmentResponse])
def list_treatments(patient_id: UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR, UserRole.PATIENT))) -> list[TreatmentResponse]:
    patient = _patient(db, patient_id); _accessible_patient(user, patient, db)
    return list(db.scalars(select(Treatment).where(Treatment.patient_id == patient.id).order_by(Treatment.started_at.desc().nullslast(), Treatment.id)).all())


@router.get("/patient/me/treatments", response_model=list[TreatmentResponse])
def my_treatments(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[TreatmentResponse]:
    patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is None: raise HTTPException(status_code=404, detail="Patient profile not found")
    return list(db.scalars(select(Treatment).where(Treatment.patient_id == patient.id).order_by(Treatment.id)).all())


@router.post("/doctor/patients/{patient_id}/treatments", response_model=TreatmentResponse, status_code=status.HTTP_201_CREATED)
def add_treatment(patient_id: UUID, payload: TreatmentCreateRequest, db: Session = Depends(get_db), doctor_user: User = Depends(require_roles(UserRole.DOCTOR))) -> TreatmentResponse:
    patient = _patient(db, patient_id); doctor = _doctor_for_user(db, doctor_user); _require_assignment(db, doctor, patient.id)
    if payload.admission_id and (db.get(Admission, payload.admission_id) is None or db.get(Admission, payload.admission_id).patient_id != patient.id): raise HTTPException(status_code=400, detail="Admission does not belong to patient")
    if payload.admission_id and AdmissionStatus(db.get(Admission, payload.admission_id).status) != AdmissionStatus.ADMITTED: raise HTTPException(status_code=409, detail="Treatments can only be added to an active admission")
    treatment = Treatment(patient_id=patient.id, doctor_id=doctor.id, diagnosis=payload.diagnosis, treatment_plan=payload.treatment_plan, admission_id=payload.admission_id, status=TreatmentStatus.ADMITTED); db.add(treatment); db.flush()
    db.add(TreatmentStatusHistory(treatment_id=treatment.id, previous_status=None, status=TreatmentStatus.ADMITTED, changed_by_user_id=doctor_user.id, notes="Treatment created"))
    _notify(db, user_id=patient.user_id, patient_id=patient.id, title="Treatment plan updated", body="Your doctor added a treatment plan to your record.", notification_type="TREATMENT")
    if payload.admission_id:  # a new open treatment means the admission is no longer clinically ready (Phase 9)
        discharge_service.sync_discharge_state(db, db.get(Admission, payload.admission_id), actor=doctor_user, notes=f"New treatment added: {payload.diagnosis[:120]}")
    record_audit(db, action="treatment_created", entity_type="Treatment", entity_id=treatment.id, actor_user_id=doctor_user.id); db.commit(); db.refresh(treatment)
    return treatment


@router.patch("/doctor/treatments/{treatment_id}", response_model=TreatmentResponse)
def update_treatment(treatment_id: UUID, payload: TreatmentUpdateRequest, db: Session = Depends(get_db), doctor_user: User = Depends(require_roles(UserRole.DOCTOR))) -> TreatmentResponse:
    treatment = db.get(Treatment, treatment_id)
    if treatment is None: raise HTTPException(status_code=404, detail="Treatment not found")
    doctor = _doctor_for_user(db, doctor_user); _require_assignment(db, doctor, treatment.patient_id)
    if treatment.doctor_id != doctor.id: raise HTTPException(status_code=403, detail="Only the treating doctor can edit this treatment")
    if TreatmentStatus(treatment.status) == TreatmentStatus.DISCHARGED: raise HTTPException(status_code=409, detail="A discharged treatment can no longer be edited")
    changes = payload.model_dump(exclude_unset=True)
    revision = discharge_service.record_treatment_revision(db, treatment, actor=doctor_user, changes=changes)  # keep the replaced values (Phase 9)
    for field, value in changes.items(): setattr(treatment, field, value)
    record_audit(db, action="treatment_updated", entity_type="Treatment", entity_id=treatment.id, actor_user_id=doctor_user.id, details={"revision_recorded": revision is not None}); db.commit(); db.refresh(treatment)
    return treatment


@router.patch("/doctor/treatments/{treatment_id}/status", response_model=TreatmentResponse)
def update_treatment_status(treatment_id: UUID, payload: TreatmentStatusRequest, db: Session = Depends(get_db), doctor_user: User = Depends(require_roles(UserRole.DOCTOR))) -> TreatmentResponse:
    treatment = db.get(Treatment, treatment_id)
    if treatment is None: raise HTTPException(status_code=404, detail="Treatment not found")
    doctor = _doctor_for_user(db, doctor_user); _require_assignment(db, doctor, treatment.patient_id)
    if treatment.doctor_id != doctor.id: raise HTTPException(status_code=403, detail="Only the treating doctor can update this treatment")
    previous = TreatmentStatus(treatment.status)
    if previous == payload.status: raise HTTPException(status_code=400, detail="Treatment already has this status")
    # Phase 9: final discharge is completed by an administrator through discharge management, and a
    # doctor may withdraw readiness (READY_FOR_DISCHARGE -> TREATMENT_ONGOING) while the patient is admitted.
    if payload.status == TreatmentStatus.DISCHARGED: raise HTTPException(status_code=400, detail="Final discharge is completed by an administrator through discharge management")
    allowed = {TreatmentStatus.ADMITTED: {TreatmentStatus.TREATMENT_ONGOING}, TreatmentStatus.TREATMENT_ONGOING: {TreatmentStatus.READY_FOR_DISCHARGE}, TreatmentStatus.READY_FOR_DISCHARGE: {TreatmentStatus.TREATMENT_ONGOING}, TreatmentStatus.DISCHARGED: set()}
    if payload.status not in allowed.get(previous, set()): raise HTTPException(status_code=400, detail=f"Invalid status transition from {previous.value}")
    admission = db.get(Admission, treatment.admission_id) if treatment.admission_id else None
    if admission is not None and AdmissionStatus(admission.status) != AdmissionStatus.ADMITTED: raise HTTPException(status_code=409, detail="The admission for this treatment is no longer active")
    if admission is not None and payload.status == TreatmentStatus.READY_FOR_DISCHARGE:
        blockers = discharge_service.clinical_record_blockers(db, admission, discharge_service.active_policy(db)[0])
        if blockers: raise HTTPException(status_code=409, detail={"message": "Clinical records required for discharge are incomplete", "blockers": blockers})
    discharge_service.set_treatment_status(db, treatment, payload.status, actor=doctor_user, notes=payload.notes)
    patient = treatment.patient; _notify(db, user_id=patient.user_id, patient_id=patient.id, title="Treatment status updated", body=f"Your treatment status is now {payload.status.value.replace('_', ' ').title()}.", notification_type="TREATMENT")
    if admission is not None: discharge_service.sync_discharge_state(db, admission, actor=doctor_user, notes=payload.notes)
    record_audit(db, action="treatment_status_changed", entity_type="Treatment", entity_id=treatment.id, actor_user_id=doctor_user.id, details={"previous_status": previous.value, "new_status": payload.status.value}); db.commit(); db.refresh(treatment)
    return treatment


@router.post("/doctor/patients/{patient_id}/documents", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
def upload_medical_record(patient_id: UUID, file: UploadFile = File(...), title: str | None = Form(default=None), db: Session = Depends(get_db), doctor_user: User = Depends(require_roles(UserRole.DOCTOR))) -> DocumentResponse:
    patient = _patient(db, patient_id); _require_assignment(db, _doctor_for_user(db, doctor_user), patient.id)
    allowed_types = {"application/pdf", "image/jpeg", "image/png"}
    if file.content_type not in allowed_types: raise HTTPException(status_code=415, detail="Only PDF, JPEG, and PNG medical records are permitted")
    contents = file.file.read()
    if len(contents) > 10 * 1024 * 1024: raise HTTPException(status_code=413, detail="Medical record must be 10 MB or smaller")
    root = Path(get_settings().storage_dir) / "medical-records"; root.mkdir(parents=True, exist_ok=True)
    storage_key = f"medical-records/{UUID(int=secrets.randbits(128))}{Path(file.filename or 'record').suffix.lower()}"
    target = Path(get_settings().storage_dir) / storage_key; target.write_bytes(contents)
    document = Document(patient_id=patient.id, uploaded_by_user_id=doctor_user.id, file_name=title or file.filename or "medical-record", storage_key=storage_key, mime_type=file.content_type, status=DocumentStatus.UPLOADED); db.add(document); db.flush()
    _notify(db, user_id=patient.user_id, patient_id=patient.id, title="Medical record added", body="A medical record was added to your patient file.", notification_type="DOCUMENT")
    record_audit(db, action="medical_record_uploaded", entity_type="Document", entity_id=document.id, actor_user_id=doctor_user.id); db.commit(); db.refresh(document)
    return document


@router.get("/patient/me/notifications", response_model=list[NotificationResponse])
def my_notifications(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[NotificationResponse]:
    return list(db.scalars(select(Notification).where(Notification.user_id == user.id).order_by(Notification.created_at.desc())).all())


@router.get("/patient/me/doctor", response_model=list[DoctorResponse])
def my_doctors(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[DoctorResponse]:
    patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is None: raise HTTPException(status_code=404, detail="Patient profile not found")
    doctors = db.scalars(select(Doctor).join(DoctorPatientAssignment).where(DoctorPatientAssignment.patient_id == patient.id, DoctorPatientAssignment.active.is_(True))).all()
    return [_doctor_response(doctor) for doctor in doctors]
