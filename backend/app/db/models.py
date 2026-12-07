"""Relational models for clinical, insurance, audit, and authentication data."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, event
from sqlalchemy.types import Uuid
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship
from pgvector.sqlalchemy import Vector

from app.db.base import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


class UserRole(str, enum.Enum):
    ADMIN = "ADMIN"
    DOCTOR = "DOCTOR"
    PATIENT = "PATIENT"


class AdmissionStatus(str, enum.Enum):
    ADMITTED = "ADMITTED"
    DISCHARGED = "DISCHARGED"
    CANCELLED = "CANCELLED"


class TreatmentStatus(str, enum.Enum):
    ADMITTED = "ADMITTED"
    TREATMENT_ONGOING = "TREATMENT_ONGOING"
    READY_FOR_DISCHARGE = "READY_FOR_DISCHARGE"
    DISCHARGED = "DISCHARGED"


class ApplicationStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    UNDER_REVIEW = "UNDER_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    # The simulated insurer asked for additional information (Phase 8).
    INFORMATION_REQUIRED = "INFORMATION_REQUIRED"


class InsurerDecisionType(str, enum.Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    ADDITIONAL_INFORMATION_REQUIRED = "ADDITIONAL_INFORMATION_REQUIRED"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class InsurerDecisionSource(str, enum.Enum):
    DECISION_ENGINE = "DECISION_ENGINE"
    MANUAL_REVIEWER = "MANUAL_REVIEWER"


class DocumentStatus(str, enum.Enum):
    UPLOADED = "UPLOADED"
    PROCESSING = "PROCESSING"
    PROCESSED = "PROCESSED"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    RESUBMISSION_REQUIRED = "RESUBMISSION_REQUIRED"
    PROCESSING_FAILED = "PROCESSING_FAILED"


class DocumentProcessingStatus(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ReviewStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class ClassificationMethod(str, enum.Enum):
    RULE_BASED = "RULE_BASED"
    OLLAMA = "OLLAMA"
    HUMAN = "HUMAN"


class EligibilityStatus(str, enum.Enum):
    PENDING = "PENDING"
    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"


class ApprovalStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DischargeStatus(str, enum.Enum):
    REQUESTED = "REQUESTED"
    APPROVED = "APPROVED"
    COMPLETED = "COMPLETED"


class ClinicalNoteType(str, enum.Enum):
    PROGRESS_NOTE = "PROGRESS_NOTE"
    FINAL_DIAGNOSIS = "FINAL_DIAGNOSIS"
    TREATMENT_SUMMARY = "TREATMENT_SUMMARY"
    DISCHARGE_RECOMMENDATION = "DISCHARGE_RECOMMENDATION"
    DISCHARGE_SUMMARY = "DISCHARGE_SUMMARY"
    DISCHARGE_INSTRUCTIONS = "DISCHARGE_INSTRUCTIONS"
    TREATMENT_REVISION = "TREATMENT_REVISION"  # system-written: the values a treatment edit replaced


class DischargeState(str, enum.Enum):
    """Admission-level discharge state recorded in the discharge history."""
    IN_TREATMENT = "IN_TREATMENT"
    CLINICALLY_READY = "CLINICALLY_READY"
    DISCHARGED = "DISCHARGED"


class DischargeEventType(str, enum.Enum):
    CLINICALLY_READY = "CLINICALLY_READY"
    READINESS_REVOKED = "READINESS_REVOKED"
    BILLING_RECORDED = "BILLING_RECORDED"
    PAYMENT_RECORDED = "PAYMENT_RECORDED"
    REQUIREMENT_RESOLVED = "REQUIREMENT_RESOLVED"
    EXCEPTION_AUTHORIZED = "EXCEPTION_AUTHORIZED"
    DISCHARGE_COMPLETED = "DISCHARGE_COMPLETED"


class PaymentMethod(str, enum.Enum):
    CASH = "CASH"
    CARD = "CARD"
    BANK_TRANSFER = "BANK_TRANSFER"
    CHEQUE = "CHEQUE"
    OTHER = "OTHER"


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = uuid_pk()
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(String(20), default=UserRole.PATIENT)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    activation_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    activation_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    patient: Mapped[Patient | None] = relationship(back_populates="user", uselist=False)
    doctor: Mapped[Doctor | None] = relationship(back_populates="user", uselist=False)
    auth_sessions: Mapped[list[AuthSession]] = relationship(back_populates="user", cascade="all, delete-orphan")
    audit_logs: Mapped[list[AuditLog]] = relationship(back_populates="actor")


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_jti: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    user: Mapped[User] = relationship(back_populates="auth_sessions")


class Department(Base):
    __tablename__ = "departments"
    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    doctors: Mapped[list[Doctor]] = relationship(back_populates="department")


class Patient(Base):
    __tablename__ = "patients"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    medical_record_number: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    date_of_birth: Mapped[date] = mapped_column(Date)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    emergency_contact_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    emergency_contact_phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    user: Mapped[User] = relationship(back_populates="patient")
    assignments: Mapped[list[DoctorPatientAssignment]] = relationship(back_populates="patient")
    admissions: Mapped[list[Admission]] = relationship(back_populates="patient")
    treatments: Mapped[list[Treatment]] = relationship(back_populates="patient")
    applications: Mapped[list[InsuranceApplication]] = relationship(back_populates="patient")
    documents: Mapped[list[Document]] = relationship(back_populates="patient")
    eligibility_checks: Mapped[list[EligibilityCheck]] = relationship(back_populates="patient")
    discharges: Mapped[list[Discharge]] = relationship(back_populates="patient")
    notifications: Mapped[list[Notification]] = relationship(back_populates="patient")


class Doctor(Base):
    __tablename__ = "doctors"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    department_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("departments.id", ondelete="SET NULL"), nullable=True)
    license_number: Mapped[str] = mapped_column(String(80), unique=True)
    specialty: Mapped[str | None] = mapped_column(String(120), nullable=True)
    user: Mapped[User] = relationship(back_populates="doctor")
    department: Mapped[Department | None] = relationship(back_populates="doctors")
    assignments: Mapped[list[DoctorPatientAssignment]] = relationship(back_populates="doctor")
    treatments: Mapped[list[Treatment]] = relationship(back_populates="doctor")
    admissions: Mapped[list[Admission]] = relationship(back_populates="admitting_doctor")
    discharges: Mapped[list[Discharge]] = relationship(back_populates="initiated_by_doctor")


class DoctorPatientAssignment(Base):
    __tablename__ = "doctor_patient_assignments"
    id: Mapped[uuid.UUID] = uuid_pk()
    doctor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("doctors.id", ondelete="CASCADE"))
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"))
    assigned_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    unassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    doctor: Mapped[Doctor] = relationship(back_populates="assignments")
    patient: Mapped[Patient] = relationship(back_populates="assignments")


class Admission(Base):
    __tablename__ = "admissions"
    id: Mapped[uuid.UUID] = uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    admitting_doctor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[AdmissionStatus] = mapped_column(String(20), default=AdmissionStatus.ADMITTED)
    reason: Mapped[str] = mapped_column(Text)
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    discharged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    patient: Mapped[Patient] = relationship(back_populates="admissions")
    admitting_doctor: Mapped[Doctor | None] = relationship(back_populates="admissions")
    treatments: Mapped[list[Treatment]] = relationship(back_populates="admission")
    discharges: Mapped[list[Discharge]] = relationship(back_populates="admission")


class Treatment(Base):
    __tablename__ = "treatments"
    id: Mapped[uuid.UUID] = uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    doctor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("doctors.id"))
    admission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admissions.id", ondelete="SET NULL"), nullable=True)
    diagnosis: Mapped[str] = mapped_column(Text)
    treatment_plan: Mapped[str] = mapped_column(Text)
    status: Mapped[TreatmentStatus] = mapped_column(String(30), default=TreatmentStatus.ADMITTED)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    patient: Mapped[Patient] = relationship(back_populates="treatments")
    doctor: Mapped[Doctor] = relationship(back_populates="treatments")
    admission: Mapped[Admission | None] = relationship(back_populates="treatments")
    status_history: Mapped[list[TreatmentStatusHistory]] = relationship(back_populates="treatment", cascade="all, delete-orphan")


class TreatmentStatusHistory(Base):
    __tablename__ = "treatment_status_history"
    id: Mapped[uuid.UUID] = uuid_pk()
    treatment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("treatments.id", ondelete="CASCADE"))
    changed_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    previous_status: Mapped[TreatmentStatus | None] = mapped_column(String(30), nullable=True)
    status: Mapped[TreatmentStatus] = mapped_column(String(30))
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    treatment: Mapped[Treatment] = relationship(back_populates="status_history")


class InsuranceProvider(Base):
    __tablename__ = "insurance_providers"
    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(180), unique=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    contact_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    schemes: Mapped[list[InsuranceScheme]] = relationship(back_populates="provider")


class InsuranceScheme(Base):
    __tablename__ = "insurance_schemes"
    id: Mapped[uuid.UUID] = uuid_pk()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_providers.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(180))
    code: Mapped[str] = mapped_column(String(50), unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    eligibility_conditions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    applicable_policies: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    provider: Mapped[InsuranceProvider] = relationship(back_populates="schemes")
    packages: Mapped[list[InsurancePackage]] = relationship(back_populates="scheme")


class InsurancePackage(Base):
    __tablename__ = "insurance_packages"
    id: Mapped[uuid.UUID] = uuid_pk()
    scheme_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_schemes.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(180))
    code: Mapped[str] = mapped_column(String(50), unique=True)
    coverage_limit: Mapped[int] = mapped_column(Integer)
    waiting_period_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    benefits: Mapped[list[str]] = mapped_column(JSON, default=list)
    exclusions: Mapped[list[str]] = mapped_column(JSON, default=list)
    applicable_conditions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    scheme: Mapped[InsuranceScheme] = relationship(back_populates="packages")
    policy_versions: Mapped[list[PolicyVersion]] = relationship(back_populates="package")
    applications: Mapped[list[InsuranceApplication]] = relationship(back_populates="package")


class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = (UniqueConstraint("package_id", "version_number", name="uq_policy_package_version"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    package_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_packages.id", ondelete="CASCADE"))
    version_number: Mapped[int] = mapped_column(Integer)
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    policy_details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    package: Mapped[InsurancePackage] = relationship(back_populates="policy_versions")
    rules: Mapped[list[PolicyRule]] = relationship(back_populates="policy_version", cascade="all, delete-orphan")
    document_requirements: Mapped[list[DocumentRequirement]] = relationship(back_populates="policy_version", cascade="all, delete-orphan")
    applications: Mapped[list[InsuranceApplication]] = relationship(back_populates="policy_version")


class PolicyRule(Base):
    __tablename__ = "policy_rules"
    id: Mapped[uuid.UUID] = uuid_pk()
    policy_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_versions.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text)
    rule_type: Mapped[str] = mapped_column(String(50))
    rule_value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    policy_version: Mapped[PolicyVersion] = relationship(back_populates="rules")


class DocumentRequirement(Base):
    __tablename__ = "document_requirements"
    id: Mapped[uuid.UUID] = uuid_pk()
    policy_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_versions.id", ondelete="CASCADE"))
    document_type: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    policy_version: Mapped[PolicyVersion] = relationship(back_populates="document_requirements")
    documents: Mapped[list[Document]] = relationship(back_populates="requirement")


class InsuranceApplication(Base):
    __tablename__ = "insurance_applications"
    id: Mapped[uuid.UUID] = uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    admission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admissions.id", ondelete="RESTRICT"), index=True, nullable=True)
    requested_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    package_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_packages.id"))
    policy_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_versions.id"))
    status: Mapped[ApplicationStatus] = mapped_column(String(20), default=ApplicationStatus.DRAFT)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    patient: Mapped[Patient] = relationship(back_populates="applications")
    package: Mapped[InsurancePackage] = relationship(back_populates="applications")
    policy_version: Mapped[PolicyVersion] = relationship(back_populates="applications")
    documents: Mapped[list[Document]] = relationship(back_populates="application")
    eligibility_checks: Mapped[list[EligibilityCheck]] = relationship(back_populates="application")
    approvals: Mapped[list[InsuranceApproval]] = relationship(back_populates="application")
    history: Mapped[list[InsuranceApplicationHistory]] = relationship(back_populates="application", cascade="all, delete-orphan", order_by="InsuranceApplicationHistory.changed_at")


class InsuranceApplicationHistory(Base):
    __tablename__ = "insurance_application_history"
    id: Mapped[uuid.UUID] = uuid_pk()
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_applications.id", ondelete="CASCADE"), index=True)
    previous_status: Mapped[ApplicationStatus | None] = mapped_column(String(20), nullable=True)
    new_status: Mapped[ApplicationStatus] = mapped_column(String(20))
    changed_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    application: Mapped[InsuranceApplication] = relationship(back_populates="history")


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[uuid.UUID] = uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurance_applications.id", ondelete="SET NULL"), nullable=True)
    document_requirement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_requirements.id", ondelete="SET NULL"), nullable=True)
    uploaded_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    file_name: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    mime_type: Mapped[str] = mapped_column(String(120))
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    document_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    resubmission_of_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[DocumentStatus] = mapped_column(String(30), default=DocumentStatus.UPLOADED)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    patient: Mapped[Patient] = relationship(back_populates="documents")
    application: Mapped[InsuranceApplication | None] = relationship(back_populates="documents")
    requirement: Mapped[DocumentRequirement | None] = relationship(back_populates="documents")
    reviews: Mapped[list[DocumentReview]] = relationship(back_populates="document", cascade="all, delete-orphan")
    status_history: Mapped[list[DocumentStatusHistory]] = relationship(back_populates="document", cascade="all, delete-orphan", order_by="DocumentStatusHistory.changed_at")
    ocr_result: Mapped[DocumentOCR | None] = relationship(back_populates="document", uselist=False, cascade="all, delete-orphan")
    classification: Mapped[DocumentClassification | None] = relationship(back_populates="document", uselist=False, cascade="all, delete-orphan")
    extraction: Mapped[DocumentExtraction | None] = relationship(back_populates="document", uselist=False, cascade="all, delete-orphan")
    processing_job: Mapped[DocumentProcessingJob | None] = relationship(back_populates="document", uselist=False, cascade="all, delete-orphan")


class DocumentProcessingJob(Base):
    __tablename__ = "document_processing_jobs"
    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), unique=True, index=True)
    status: Mapped[DocumentProcessingStatus] = mapped_column(String(20), default=DocumentProcessingStatus.PENDING, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    document: Mapped[Document] = relationship(back_populates="processing_job")


class DocumentReview(Base):
    __tablename__ = "document_reviews"
    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[ReviewStatus] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    document: Mapped[Document] = relationship(back_populates="reviews")


class DocumentStatusHistory(Base):
    __tablename__ = "document_status_history"
    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    previous_status: Mapped[DocumentStatus | None] = mapped_column(String(30), nullable=True)
    new_status: Mapped[DocumentStatus] = mapped_column(String(30))
    changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    document: Mapped[Document] = relationship(back_populates="status_history")


class DocumentOCR(Base):
    __tablename__ = "document_ocr"
    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), unique=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    document: Mapped[Document] = relationship(back_populates="ocr_result")


class DocumentClassification(Base):
    __tablename__ = "document_classifications"
    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), unique=True)
    document_type: Mapped[str] = mapped_column(String(80))
    confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    method: Mapped[str] = mapped_column(String(30))
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    classified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    document: Mapped[Document] = relationship(back_populates="classification")


class DocumentExtraction(Base):
    __tablename__ = "document_extractions"
    id: Mapped[uuid.UUID] = uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), unique=True)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    missing_fields: Mapped[list[str]] = mapped_column(JSON, default=list)
    uncertain_fields: Mapped[list[str]] = mapped_column(JSON, default=list)
    method: Mapped[str] = mapped_column(String(30), default="RULE_BASED")
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    document: Mapped[Document] = relationship(back_populates="extraction")


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    id: Mapped[uuid.UUID] = uuid_pk()
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=True, index=True)
    policy_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("policy_versions.id", ondelete="CASCADE"), nullable=True, index=True)
    provider_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurance_providers.id", ondelete="CASCADE"), nullable=True, index=True)
    scheme_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurance_schemes.id", ondelete="CASCADE"), nullable=True, index=True)
    package_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurance_packages.id", ondelete="CASCADE"), nullable=True, index=True)
    source_kind: Mapped[str] = mapped_column(String(30))
    source_section: Mapped[str | None] = mapped_column(String(200), nullable=True)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(768))
    embedding_model: Mapped[str] = mapped_column(String(150))
    embedding_dimensions: Mapped[int] = mapped_column(Integer)
    source_status: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EligibilityCheck(Base):
    __tablename__ = "eligibility_checks"
    id: Mapped[uuid.UUID] = uuid_pk()
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_applications.id", ondelete="CASCADE"))
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"))
    checked_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[EligibilityStatus] = mapped_column(String(20))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    application: Mapped[InsuranceApplication] = relationship(back_populates="eligibility_checks")
    patient: Mapped[Patient] = relationship(back_populates="eligibility_checks")


class InsuranceApproval(Base):
    __tablename__ = "insurance_approvals"
    id: Mapped[uuid.UUID] = uuid_pk()
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_applications.id", ondelete="CASCADE"))
    approved_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[ApprovalStatus] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    application: Mapped[InsuranceApplication] = relationship(back_populates="approvals")


class Discharge(Base):
    """Final discharge record (Phase 9). Written once at completion and never changed."""
    __tablename__ = "discharges"
    __table_args__ = (UniqueConstraint("admission_id", name="uq_discharge_admission"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"))
    admission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admissions.id", ondelete="CASCADE"))
    initiated_by_doctor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("doctors.id"))
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[DischargeStatus] = mapped_column(String(20), default=DischargeStatus.REQUESTED)
    summary: Mapped[str] = mapped_column(Text)
    discharged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Phase 9 (migration 0015). Nullable at the database level so that the migration is additive.
    reference_number: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True)
    discharged_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    final_diagnosis: Mapped[str | None] = mapped_column(Text, nullable=True)
    treatment_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    discharge_recommendations: Mapped[str | None] = mapped_column(Text, nullable=True)
    discharge_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="RESTRICT"), nullable=True)
    insurance_application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurance_applications.id", ondelete="RESTRICT"), nullable=True)
    insurance_decision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurer_decisions.id", ondelete="RESTRICT"), nullable=True)
    insurance_decision_reference: Mapped[str | None] = mapped_column(String(60), nullable=True)
    insurance: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    billing: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    administrative_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=True)
    patient: Mapped[Patient] = relationship(back_populates="discharges")
    admission: Mapped[Admission] = relationship(back_populates="discharges")
    initiated_by_doctor: Mapped[Doctor] = relationship(back_populates="discharges")


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), nullable=True)
    notification_type: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    patient: Mapped[Patient | None] = relationship(back_populates="notifications")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[uuid.UUID] = uuid_pk()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(100))
    entity_type: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    actor: Mapped[User | None] = relationship(back_populates="audit_logs")

    __table_args__ = (
        # Login throttling counts recent failures per account and per client address (Phase 10).
        Index("ix_audit_logs_action_entity_created", "action", "entity_id", "created_at"),
        Index("ix_audit_logs_action_ip_created", "action", "ip_address", "created_at"),
    )


class AgentConversation(Base):
    __tablename__ = "agent_conversations"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_type: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    messages: Mapped[list[AgentConversationMessage]] = relationship(back_populates="conversation", cascade="all, delete-orphan", order_by="AgentConversationMessage.created_at")


class AgentConversationMessage(Base):
    __tablename__ = "agent_conversation_messages"
    id: Mapped[uuid.UUID] = uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    conversation: Mapped[AgentConversation] = relationship(back_populates="messages")


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[uuid.UUID] = uuid_pk()
    agent_type: Mapped[str] = mapped_column(String(50), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("patients.id", ondelete="SET NULL"), nullable=True, index=True)
    application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurance_applications.id", ondelete="SET NULL"), nullable=True, index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_conversations.id", ondelete="SET NULL"), nullable=True, index=True)
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(30), index=True)
    input_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actions: Mapped[list[AgentAction]] = relationship(back_populates="run", cascade="all, delete-orphan", order_by="AgentAction.created_at")


class AgentAction(Base):
    __tablename__ = "agent_actions"
    id: Mapped[uuid.UUID] = uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    node_name: Mapped[str] = mapped_column(String(80))
    tool_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(30))
    input_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    output_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    run: Mapped[AgentRun] = relationship(back_populates="actions")


class SimulatedInsurer(Base):
    """A configurable simulated insurer for one insurance provider (development only).

    ``rules`` holds the deterministic decision-engine configuration; ``rules_version``
    increases on every change and is snapshotted on each submission.
    """
    __tablename__ = "simulated_insurers"
    id: Mapped[uuid.UUID] = uuid_pk()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_providers.id", ondelete="RESTRICT"), unique=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(180))
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    rules_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    provider: Mapped[InsuranceProvider] = relationship()


class InsurerSubmission(Base):
    """One immutable submission of an application to the simulated insurer.

    The decision inputs and the rules in force are snapshotted so every decision can be
    reproduced and explained later. Resubmissions are new rows linked to the previous one.
    """
    __tablename__ = "insurer_submissions"
    __table_args__ = (UniqueConstraint("application_id", "submission_number", name="uq_insurer_submission_number"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_applications.id", ondelete="RESTRICT"))
    insurer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("simulated_insurers.id", ondelete="RESTRICT"))
    submission_number: Mapped[int] = mapped_column(Integer)
    previous_submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("insurer_submissions.id", ondelete="RESTRICT"), nullable=True)
    claim_reference: Mapped[str] = mapped_column(String(60), unique=True)
    submitted_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    policy_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_versions.id"))
    eligibility_check_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eligibility_checks.id"))
    requested_amount: Mapped[int] = mapped_column(Integer)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    rules_version: Mapped[int] = mapped_column(Integer)
    rules_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    insurer: Mapped[SimulatedInsurer] = relationship()
    decisions: Mapped[list[InsurerDecision]] = relationship(back_populates="submission", order_by="InsurerDecision.sequence")


class InsurerDecision(Base):
    """Append-only simulated insurer decision. Never updated or deleted."""
    __tablename__ = "insurer_decisions"
    __table_args__ = (UniqueConstraint("submission_id", "sequence", name="uq_insurer_decision_sequence"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    submission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurer_submissions.id", ondelete="RESTRICT"))
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insurance_applications.id", ondelete="RESTRICT"))
    insurer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("simulated_insurers.id", ondelete="RESTRICT"))
    sequence: Mapped[int] = mapped_column(Integer)
    decision: Mapped[InsurerDecisionType] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    approved_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conditions: Mapped[list[str]] = mapped_column(JSON, default=list)
    missing_requirements: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    rule_results: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    reference_number: Mapped[str] = mapped_column(String(60), unique=True)
    decided_by: Mapped[InsurerDecisionSource] = mapped_column(String(30))
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    engine_version: Mapped[str] = mapped_column(String(40))
    responded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    submission: Mapped[InsurerSubmission] = relationship(back_populates="decisions")


# ---------------------------------------------------------------- Phase 9: discharge management
class ClinicalNote(Base):
    """Append-only clinical record written by an assigned doctor. A new note of the same type
    supersedes (never overwrites) the previous one."""
    __tablename__ = "clinical_notes"
    id: Mapped[uuid.UUID] = uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="RESTRICT"))
    admission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admissions.id", ondelete="RESTRICT"), nullable=True)
    treatment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("treatments.id", ondelete="RESTRICT"), nullable=True)
    author_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    author_doctor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("doctors.id"), nullable=True)
    note_type: Mapped[ClinicalNoteType] = mapped_column(String(40))
    content: Mapped[str] = mapped_column(Text)
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="RESTRICT"), nullable=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clinical_notes.id", ondelete="RESTRICT"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DischargePolicy(Base):
    """Configurable discharge business rules. Every change increments ``rules_version``; each
    discharge record keeps the rules it was validated against."""
    __tablename__ = "discharge_policies"
    id: Mapped[uuid.UUID] = uuid_pk()
    code: Mapped[str] = mapped_column(String(50), unique=True)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    rules_version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BillingStatement(Base):
    """Append-only hospital bill for an admission. A correction is a new version."""
    __tablename__ = "billing_statements"
    __table_args__ = (UniqueConstraint("admission_id", "version", name="uq_billing_statement_version"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    admission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admissions.id", ondelete="RESTRICT"))
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="RESTRICT"))
    version: Mapped[int] = mapped_column(Integer)
    line_items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    total_amount: Mapped[int] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PatientPayment(Base):
    """Append-only record of a payment received from the patient."""
    __tablename__ = "patient_payments"
    id: Mapped[uuid.UUID] = uuid_pk()
    admission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admissions.id", ondelete="RESTRICT"))
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="RESTRICT"))
    amount: Mapped[int] = mapped_column(Integer)
    method: Mapped[PaymentMethod] = mapped_column(String(30))
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DischargeEvent(Base):
    """Append-only discharge history for an admission: state changes, billing and payment
    entries, resolved administrative requirements and authorized exceptions."""
    __tablename__ = "discharge_events"
    id: Mapped[uuid.UUID] = uuid_pk()
    admission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admissions.id", ondelete="RESTRICT"))
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id", ondelete="RESTRICT"))
    event_type: Mapped[DischargeEventType] = mapped_column(String(40))
    previous_state: Mapped[DischargeState | None] = mapped_column(String(30), nullable=True)
    state: Mapped[DischargeState] = mapped_column(String(30))
    code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


Index("ix_knowledge_chunks_source_status", KnowledgeChunk.source_status)
Index("ix_knowledge_chunks_embedding_hnsw", KnowledgeChunk.embedding, postgresql_using="hnsw", postgresql_ops={"embedding": "vector_cosine_ops"})
Index("ix_assignments_patient_active",DoctorPatientAssignment.patient_id, DoctorPatientAssignment.active)
Index("uq_active_doctor_patient_assignment", DoctorPatientAssignment.doctor_id, DoctorPatientAssignment.patient_id, unique=True, postgresql_where=DoctorPatientAssignment.active.is_(True), sqlite_where=DoctorPatientAssignment.active.is_(True))

# PostgreSQL does not automatically index foreign-key columns. Add a simple
# index for every non-unique FK not already indexed explicitly.
for _table in Base.metadata.tables.values():
    for _column in _table.columns:
        if _column.foreign_keys and not _column.unique and not _column.index:
            Index(f"ix_{_table.name}_{_column.name}", _column)


# ---------------------------------------------------------------- immutable history
# Insurer submissions and decisions (Phase 8) and the clinical, billing, treatment-status and
# discharge records (Phase 9) form append-only audit trails. Any ORM attempt to modify or
# delete one fails here; PostgreSQL triggers (migrations 0014 and 0015) also reject raw SQL.
IMMUTABLE_MODELS: tuple[type, ...] = (
    InsurerSubmission, InsurerDecision,
    TreatmentStatusHistory, ClinicalNote, BillingStatement, PatientPayment, DischargeEvent, Discharge,
)
IMMUTABLE_TABLES = frozenset(model.__tablename__ for model in IMMUTABLE_MODELS)


class ImmutableRecordError(RuntimeError):
    """Raised when code tries to change append-only history."""


@event.listens_for(Session, "before_flush")
def _protect_immutable_records(session: Session, flush_context: Any, instances: Any) -> None:
    for obj in session.deleted:
        if isinstance(obj, IMMUTABLE_MODELS):
            raise ImmutableRecordError(f"{type(obj).__name__} records are append-only and cannot be deleted")
    for obj in session.dirty:
        if isinstance(obj, IMMUTABLE_MODELS) and session.is_modified(obj, include_collections=False):
            raise ImmutableRecordError(f"{type(obj).__name__} records are append-only and cannot be modified")


@event.listens_for(Session, "do_orm_execute")
def _protect_immutable_bulk(state: Any) -> None:
    if state.is_update or state.is_delete:
        table = getattr(state.statement, "table", None)
        if getattr(table, "name", None) in IMMUTABLE_TABLES:
            raise ImmutableRecordError(f"{table.name} is append-only")
