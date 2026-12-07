"""Synthetic scenario builders shared by the Phase 7 agent test modules."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from app.auth import hash_password, issue_access_token
from app.db.models import (
    Admission, AdmissionStatus, ApplicationStatus, Doctor, DoctorPatientAssignment, Document, DocumentClassification,
    DocumentProcessingJob, DocumentProcessingStatus, DocumentRequirement, DocumentReview, DocumentStatus,
    DocumentStatusHistory, InsuranceApplication, InsuranceApplicationHistory, InsurancePackage, InsuranceProvider,
    InsuranceScheme, Patient, PolicyVersion, ReviewStatus, Treatment, TreatmentStatus, User, UserRole,
)


def db_session(client):
    from app.db.session import get_db
    generator = client.app.dependency_overrides[get_db]()
    return next(generator), generator


def headers(db, user: User) -> dict[str, str]:
    token, _ = issue_access_token(db, user)
    return {"Authorization": f"Bearer {token}"}


def make_user(db, role: UserRole, label: str) -> User:
    user = User(email=f"{label}-{uuid4().hex[:8]}@example.com", password_hash=hash_password("correct-password"), role=role, first_name=label.title(), last_name="Synthetic", is_active=True)
    db.add(user)
    db.flush()
    return user


def make_patient(db, label: str) -> tuple[User, Patient]:
    user = make_user(db, UserRole.PATIENT, label)
    patient = Patient(user=user, medical_record_number=f"MRN-{label.upper()}-{uuid4().hex[:6]}", date_of_birth=date(1985, 6, 15), phone="+1-555-0100")
    db.add(patient)
    db.flush()
    return user, patient


def build_scenario(db, label: str = "alpha", *, requested_amount: int | None = 500, requirements: tuple[tuple[str, bool], ...] = (("IDENTITY_PROOF", True), ("HOSPITAL_BILL", True), ("PRESCRIPTION", False))) -> SimpleNamespace:
    """An admin plus one patient with an active admission and a SUBMITTED application."""
    admin = make_user(db, UserRole.ADMIN, f"{label}-admin")
    patient_user, patient = make_patient(db, label)
    code = f"{label.upper()}-{uuid4().hex[:6]}"
    provider = InsuranceProvider(name=f"Synthetic Provider {code}", code=f"P-{code}")
    scheme = InsuranceScheme(provider=provider, name=f"Synthetic Scheme {code}", code=f"S-{code}", eligibility_conditions={"min_age": 18})
    package = InsurancePackage(scheme=scheme, name=f"Synthetic Package {code}", code=f"K-{code}", coverage_limit=1000, applicable_conditions={"required_fields": ["requested_amount"]}, is_simulated=True)
    policy = PolicyVersion(package=package, version_number=1, effective_from=date(2020, 1, 1), policy_details={"label": "SIMULATED"},
                           document_requirements=[DocumentRequirement(document_type=doc_type, required=required, description=f"{doc_type} description") for doc_type, required in requirements])
    admission = Admission(patient=patient, status=AdmissionStatus.ADMITTED, reason="Synthetic observation", admitted_at=datetime.now(timezone.utc))
    db.add_all([provider, scheme, package, policy, admission])
    db.flush()
    application = InsuranceApplication(patient_id=patient.id, admission_id=admission.id, package_id=package.id, policy_version_id=policy.id,
                                       requested_amount=requested_amount, status=ApplicationStatus.SUBMITTED, submitted_at=datetime.now(timezone.utc))
    db.add(application)
    db.flush()
    db.add_all([InsuranceApplicationHistory(application_id=application.id, previous_status=None, new_status=ApplicationStatus.DRAFT, changed_by_user_id=admin.id, notes="Application created"),
                InsuranceApplicationHistory(application_id=application.id, previous_status=ApplicationStatus.DRAFT, new_status=ApplicationStatus.SUBMITTED, changed_by_user_id=admin.id, notes="Submitted")])
    db.commit()
    requirement = {req.document_type: req for req in policy.document_requirements}
    return SimpleNamespace(admin=admin, patient_user=patient_user, patient=patient, provider=provider, scheme=scheme, package=package,
                           policy=policy, admission=admission, application=application, requirement=requirement)


def add_document(db, scenario: SimpleNamespace, *, document_type: str, status: DocumentStatus, requirement: str | None = None,
                 reason: str | None = None, needs_review: bool = False, job_status: DocumentProcessingStatus | None = DocumentProcessingStatus.COMPLETED,
                 file_name: str | None = None) -> Document:
    document = Document(patient_id=scenario.patient.id, application_id=scenario.application.id, uploaded_by_user_id=scenario.patient_user.id,
                        document_requirement_id=scenario.requirement[requirement].id if requirement else None,
                        file_name=file_name or f"{document_type.lower()}.pdf", storage_key=f"insurance-documents/{uuid4().hex}", mime_type="application/pdf",
                        file_size=10, content_hash=uuid4().hex, document_type=document_type, status=status)
    db.add(document)
    db.flush()
    db.add(DocumentStatusHistory(document_id=document.id, previous_status=None, new_status=DocumentStatus.UPLOADED, changed_by_user_id=scenario.patient_user.id, reason="Uploaded"))
    if job_status is not None:
        db.add(DocumentProcessingJob(document_id=document.id, status=job_status, attempts=1))
    if status not in {DocumentStatus.UPLOADED, DocumentStatus.PROCESSING}:
        db.add(DocumentClassification(document_id=document.id, document_type=document_type.upper().replace(" ", "_"), confidence=40 if needs_review else 90, method="RULE_BASED", needs_review=needs_review))
    if status in {DocumentStatus.VERIFIED, DocumentStatus.REJECTED, DocumentStatus.RESUBMISSION_REQUIRED}:
        db.add(DocumentReview(document_id=document.id, reviewer_id=scenario.admin.id, status=ReviewStatus.APPROVED if status == DocumentStatus.VERIFIED else ReviewStatus.REJECTED, notes=reason))
        db.add(DocumentStatusHistory(document_id=document.id, previous_status=DocumentStatus.PROCESSED, new_status=status, changed_by_user_id=scenario.admin.id, reason=reason))
    db.commit()
    return document


def add_clinical_records(db, scenario: SimpleNamespace) -> SimpleNamespace:
    """A doctor assigned to the scenario patient with one ongoing treatment."""
    doctor_user = make_user(db, UserRole.DOCTOR, "doctor")
    doctor = Doctor(user=doctor_user, license_number=f"LIC-{uuid4().hex[:8]}")
    db.add(doctor)
    db.flush()
    db.add(DoctorPatientAssignment(doctor_id=doctor.id, patient_id=scenario.patient.id, assigned_by_user_id=scenario.admin.id))
    treatment = Treatment(patient_id=scenario.patient.id, doctor_id=doctor.id, admission_id=scenario.admission.id, diagnosis="Synthetic diagnosis", treatment_plan="Synthetic plan", status=TreatmentStatus.TREATMENT_ONGOING)
    db.add(treatment)
    db.commit()
    return SimpleNamespace(doctor_user=doctor_user, doctor=doctor, treatment=treatment)
