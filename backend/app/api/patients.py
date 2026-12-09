from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.auth import create_activation_token, hash_password, require_roles
from app.db.models import Doctor, DoctorPatientAssignment, Patient, User, UserRole
from app.db.session import get_db
from app.schemas import PatientCreateRequest, PatientCreateResponse, PatientResponse

router = APIRouter(prefix="/patients", tags=["patients"])


@router.post("", response_model=PatientCreateResponse, status_code=status.HTTP_201_CREATED)
def create_patient(
    payload: PatientCreateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> PatientCreateResponse:
    import secrets

    medical_record_number = (payload.medical_record_number or "").strip()
    if not medical_record_number:
        # The public registration workflow never chooses its own identifier. A unique
        # database constraint remains the final collision guard if concurrent requests race.
        while True:
            medical_record_number = f"HSP-{datetime.now().year}-{secrets.token_hex(6).upper()}"
            if db.scalar(select(Patient.id).where(Patient.medical_record_number == medical_record_number)) is None:
                break

    user = User(
        email=payload.email.lower(),
        password_hash=hash_password(secrets.token_urlsafe(32)),
        role=UserRole.PATIENT,
        first_name=payload.first_name,
        last_name=payload.last_name,
        is_active=False,
    )
    activation_token = create_activation_token(user)
    patient = Patient(
        user=user,
        medical_record_number=medical_record_number,
        date_of_birth=payload.date_of_birth,
        phone=payload.phone,
        address=payload.address,
    )
    db.add(patient)
    actor = _
    try:
        db.flush()  # a duplicate email or record number fails here, before the audit entry
        record_audit(db, action="patient_account_created", entity_type="Patient", actor_user_id=actor.id, entity_id=patient.id, details={"role": "PATIENT"})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email or medical record number already exists") from None
    db.refresh(patient)
    response = PatientCreateResponse.model_validate({**PatientResponse.model_validate(patient).model_dump(), "activation_token": activation_token})
    return response


@router.get("/me", response_model=PatientResponse)
def my_patient_record(
    current_user: User = Depends(require_roles(UserRole.PATIENT)),
    db: Session = Depends(get_db),
) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.user_id == current_user.id))
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patient profile not found")
    return patient


@router.get("/{patient_id}", response_model=PatientResponse)
def get_patient(
    patient_id: str,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR)),
    db: Session = Depends(get_db),
) -> Patient:
    from uuid import UUID
    try:
        patient_uuid = UUID(patient_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found") from None
    patient = db.get(Patient, patient_uuid)
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found")
    if current_user.role == UserRole.DOCTOR:
        doctor = db.scalar(select(Doctor).where(Doctor.user_id == current_user.id))
        assigned = doctor is not None and db.scalar(
            select(DoctorPatientAssignment.id).where(
                DoctorPatientAssignment.doctor_id == doctor.id,
                DoctorPatientAssignment.patient_id == patient_uuid,
                DoctorPatientAssignment.active.is_(True),
            )
        ) is not None
        if not assigned:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Patient is not assigned to this doctor")
    return patient
