from datetime import date, datetime
from uuid import UUID

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.db.models import (
    AdmissionStatus, ApplicationStatus, ApprovalStatus, ClinicalNoteType, DocumentStatus,
    EligibilityStatus, PaymentMethod, TreatmentStatus, UserRole,
)


class LoginRequest(BaseModel):
    email: EmailStr | None = None
    patient_id: str | None = Field(default=None, min_length=1, max_length=50)
    password: str = Field(min_length=8, max_length=128)
    portal: Literal["STAFF", "PATIENT"] | None = None

    @model_validator(mode="after")
    def exactly_one_login_identifier(self) -> "LoginRequest":
        if (self.email is None) == (self.patient_id is None):
            raise ValueError("Provide either an email address or patient ID")
        if self.portal == "PATIENT" and self.patient_id is None:
            raise ValueError("Patient sign-in requires a patient ID")
        if self.portal == "STAFF" and self.email is None:
            raise ValueError("Staff sign-in requires an email address")
        return self


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: "UserResponse"


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    email: EmailStr
    first_name: str
    last_name: str
    role: UserRole
    is_active: bool


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class ActivationRequest(BaseModel):
    token: str = Field(min_length=20)
    password: str = Field(min_length=8, max_length=128)


class PatientCreateRequest(BaseModel):
    email: EmailStr
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    date_of_birth: date
    medical_record_number: str | None = Field(default=None, min_length=1, max_length=50)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None


class PatientResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    user_id: UUID
    medical_record_number: str
    date_of_birth: date
    phone: str | None
    address: str | None


class PatientCreateResponse(PatientResponse):
    activation_token: str


class ActivationTokenResponse(BaseModel):
    """A one-time account activation token. The administrator hands it to the account holder
    out of band (the system sends no email); using it sets the password and activates the account."""
    activation_token: str
    expires_at: datetime


class PatientUpdateRequest(BaseModel):
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    date_of_birth: date | None = None
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None


class AccountStatusRequest(BaseModel):
    is_active: bool


class PatientListItem(PatientResponse):
    first_name: str
    last_name: str
    email: EmailStr
    is_active: bool


class DoctorCreateRequest(BaseModel):
    email: EmailStr
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    license_number: str = Field(min_length=1, max_length=80)
    specialty: str | None = Field(default=None, max_length=120)
    department_id: UUID | None = None


class DoctorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    user_id: UUID
    first_name: str
    last_name: str
    email: EmailStr
    is_active: bool
    license_number: str
    specialty: str | None
    department_id: UUID | None
    department_name: str | None = None


class DoctorCreateResponse(DoctorResponse):
    activation_token: str


class DoctorUpdateRequest(BaseModel):
    specialty: str | None = Field(default=None, max_length=120)
    department_id: UUID | None = None


class DepartmentCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None


class DepartmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    description: str | None


class DepartmentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None


class AssignmentRequest(BaseModel):
    doctor_id: UUID
    patient_id: UUID


class AssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    doctor_id: UUID
    patient_id: UUID
    active: bool
    assigned_at: datetime
    doctor_name: str | None = None
    patient_name: str | None = None


class AdmissionCreateRequest(BaseModel):
    patient_id: UUID
    admitting_doctor_id: UUID | None = None
    reason: str = Field(min_length=1, max_length=2000)


class AdmissionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    patient_id: UUID
    admitting_doctor_id: UUID | None
    status: AdmissionStatus
    reason: str
    admitted_at: datetime
    discharged_at: datetime | None
    patient_name: str | None = None
    doctor_name: str | None = None


class TreatmentCreateRequest(BaseModel):
    diagnosis: str = Field(min_length=1, max_length=4000)
    treatment_plan: str = Field(min_length=1, max_length=4000)
    admission_id: UUID | None = None


class TreatmentUpdateRequest(BaseModel):
    diagnosis: str | None = Field(default=None, min_length=1, max_length=4000)
    treatment_plan: str | None = Field(default=None, min_length=1, max_length=4000)


class TreatmentStatusRequest(BaseModel):
    status: TreatmentStatus
    notes: str | None = Field(default=None, max_length=2000)


class TreatmentHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    previous_status: TreatmentStatus | None
    status: TreatmentStatus
    changed_by_user_id: UUID
    notes: str | None
    created_at: datetime


class TreatmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    patient_id: UUID
    doctor_id: UUID
    admission_id: UUID | None
    diagnosis: str
    treatment_plan: str
    status: TreatmentStatus
    started_at: datetime | None
    completed_at: datetime | None
    status_history: list[TreatmentHistoryResponse] = Field(default_factory=list)


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    patient_id: UUID
    file_name: str
    mime_type: str
    status: DocumentStatus
    uploaded_at: datetime


class DocumentHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    previous_status: DocumentStatus | None
    new_status: DocumentStatus
    changed_by_user_id: UUID | None
    reason: str | None
    changed_at: datetime


class DocumentDetailResponse(DocumentResponse):
    file_size: int
    content_hash: str
    document_type: str | None
    application_id: UUID | None
    resubmission_of_id: UUID | None = None
    ocr_text: str | None = None
    ocr_error: str | None = None
    classification: dict[str, object] | None = None
    extraction: dict[str, object] | None = None
    history: list[DocumentHistoryResponse] = Field(default_factory=list)


class DocumentReviewRequest(BaseModel):
    status: DocumentStatus
    reason: str | None = Field(default=None, max_length=2000)


class KnowledgeIngestRequest(BaseModel):
    document_id: UUID | None = None
    policy_version_id: UUID | None = None


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    provider_id: UUID | None = None
    scheme_id: UUID | None = None
    package_id: UUID | None = None
    policy_version_id: UUID | None = None
    source_status: str | None = Field(default=None, max_length=40)
    limit: int = Field(default=5, ge=1, le=20)


class KnowledgeQueryResponse(BaseModel):
    answer: str
    sources: list[dict[str, object]]
    evidence_available: bool


class PatientAgentChatRequest(BaseModel):
    conversation_id: UUID | None = None
    application_id: UUID | None = None
    message: str = Field(min_length=1, max_length=4000)


class AgentSourceResponse(BaseModel):
    source_number: int | None = None
    chunk_id: UUID | None = None
    source_kind: str | None = None
    source_document_id: UUID | None = None
    policy_version_id: UUID | None = None
    section: str | None = None
    distance: float | None = None
    similarity: float | None = None


class PatientAgentChatResponse(BaseModel):
    conversation_id: UUID
    run_id: UUID
    intent: str | None = None
    answer: str
    sources: list[AgentSourceResponse] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class AgentMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    role: str
    content: str
    sources: list[dict[str, object]]
    created_at: datetime


class AgentConversationResponse(BaseModel):
    conversation_id: UUID
    agent_type: str
    messages: list[AgentMessageResponse]


class AgentConversationSummaryResponse(BaseModel):
    conversation_id: UUID
    created_at: datetime
    updated_at: datetime
    message_count: int
    last_message_preview: str | None = None


class WorkflowRunResponse(BaseModel):
    run_id: UUID
    application_id: UUID
    parent_run_id: UUID | None = None
    status: str
    route: str | None = None
    missing_documents: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    documents_requiring_review: list[UUID] = Field(default_factory=list)
    documents_processing: list[UUID] = Field(default_factory=list)
    processing_jobs_enqueued: list[UUID] = Field(default_factory=list)
    eligibility: dict[str, object] | None = None
    eligibility_preparation: dict[str, object] = Field(default_factory=dict)
    notifications_created: int = 0
    limitations: list[str] = Field(default_factory=list)
    insurer_requests: list[dict[str, object]] = Field(default_factory=list)
    insurer_submission: dict[str, object] | None = None


class AgentActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    node_name: str
    tool_name: str | None
    status: str
    input_metadata: dict[str, object]
    output_metadata: dict[str, object]
    error: str | None
    created_at: datetime


class AgentRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    agent_type: str
    user_id: UUID | None
    patient_id: UUID | None
    application_id: UUID | None
    conversation_id: UUID | None
    parent_run_id: UUID | None
    status: str
    input_summary: str | None
    output_summary: str | None
    error: str | None
    result: dict[str, object] | None
    started_at: datetime
    completed_at: datetime | None
    actions: list[AgentActionResponse] = Field(default_factory=list)


class DischargeRequest(BaseModel):
    summary: str = Field(min_length=1, max_length=4000)


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    notification_type: str
    title: str
    body: str
    read_at: datetime | None
    created_at: datetime


class InsuranceProviderCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    code: str = Field(min_length=1, max_length=50)
    contact_email: EmailStr | None = None
    contact_phone: str | None = Field(default=None, max_length=40)
    contact_address: str | None = None


class InsuranceProviderUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    contact_email: EmailStr | None = None
    contact_phone: str | None = Field(default=None, max_length=40)
    contact_address: str | None = None
    is_active: bool | None = None


class InsuranceProviderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    code: str
    contact_email: EmailStr | None
    contact_phone: str | None
    contact_address: str | None
    is_active: bool


class InsuranceSchemeCreateRequest(BaseModel):
    provider_id: UUID
    name: str = Field(min_length=1, max_length=180)
    code: str = Field(min_length=1, max_length=50)
    description: str | None = None
    eligibility_conditions: dict[str, object] = Field(default_factory=dict)
    applicable_policies: str | None = None


class InsuranceSchemeUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    description: str | None = None
    eligibility_conditions: dict[str, object] | None = None
    applicable_policies: str | None = None
    is_active: bool | None = None


class InsuranceSchemeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    provider_id: UUID
    name: str
    code: str
    description: str | None
    eligibility_conditions: dict[str, object]
    applicable_policies: str | None
    is_active: bool
    provider_name: str | None = None


class InsurancePackageCreateRequest(BaseModel):
    scheme_id: UUID
    name: str = Field(min_length=1, max_length=180)
    code: str = Field(min_length=1, max_length=50)
    coverage_limit: int = Field(gt=0)
    waiting_period_days: int = Field(default=0, ge=0)
    benefits: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    applicable_conditions: dict[str, object] = Field(default_factory=dict)
    is_simulated: bool = False


class InsurancePackageUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    coverage_limit: int | None = Field(default=None, gt=0)
    waiting_period_days: int | None = Field(default=None, ge=0)
    benefits: list[str] | None = None
    exclusions: list[str] | None = None
    applicable_conditions: dict[str, object] | None = None
    is_active: bool | None = None
    is_simulated: bool | None = None


class InsurancePackageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    scheme_id: UUID
    name: str
    code: str
    coverage_limit: int
    waiting_period_days: int
    benefits: list[str]
    exclusions: list[str]
    applicable_conditions: dict[str, object]
    is_active: bool
    is_simulated: bool
    scheme_name: str | None = None
    provider_name: str | None = None


class PolicyVersionCreateRequest(BaseModel):
    package_id: UUID
    effective_from: date
    effective_to: date | None = None
    policy_details: dict[str, object] = Field(default_factory=dict)
    rules: list["PolicyRuleRequest"] = Field(default_factory=list)
    document_requirements: list["DocumentRequirementRequest"] = Field(default_factory=list)

    @field_validator("effective_to")
    @classmethod
    def validate_effective_dates(cls, value: date | None, info):
        if value is not None and info.data.get("effective_from") and value < info.data["effective_from"]:
            raise ValueError("effective_to cannot be before effective_from")
        return value


class PolicyRuleRequest(BaseModel):
    code: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1)
    rule_type: str = Field(min_length=1, max_length=50)
    rule_value: dict[str, object] = Field(default_factory=dict)


class DocumentRequirementRequest(BaseModel):
    document_type: str = Field(min_length=1, max_length=80)
    description: str | None = None
    required: bool = True


class PolicyRuleResponse(PolicyRuleRequest):
    id: UUID


class DocumentRequirementResponse(DocumentRequirementRequest):
    id: UUID


class PolicyVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    package_id: UUID
    version_number: int
    effective_from: date
    effective_to: date | None
    policy_details: dict[str, object]
    rules: list[PolicyRuleResponse] = Field(default_factory=list)
    document_requirements: list[DocumentRequirementResponse] = Field(default_factory=list)


class InsuranceApplicationCreateRequest(BaseModel):
    patient_id: UUID | None = None
    admission_id: UUID
    package_id: UUID
    policy_version_id: UUID
    requested_amount: int = Field(gt=0)


class InsuranceApplicationStatusRequest(BaseModel):
    status: ApplicationStatus


class EligibilityResponse(BaseModel):
    id: UUID
    application_id: UUID
    patient_id: UUID
    status: EligibilityStatus
    details: dict[str, object]
    checked_at: datetime


class InsuranceApplicationHistoryResponse(BaseModel):
    id: UUID
    previous_status: ApplicationStatus | None
    new_status: ApplicationStatus
    changed_by_user_id: UUID
    notes: str | None
    changed_at: datetime


class InsuranceApplicationResponse(BaseModel):
    id: UUID
    patient_id: UUID
    admission_id: UUID | None
    requested_amount: int | None
    provider_id: UUID
    provider_name: str
    scheme_id: UUID
    scheme_name: str
    package_id: UUID
    package_name: str
    policy_version_id: UUID
    policy_version_number: int
    status: ApplicationStatus
    created_at: datetime
    submitted_at: datetime | None
    latest_eligibility: EligibilityResponse | None = None
    history: list[InsuranceApplicationHistoryResponse] = Field(default_factory=list)
    insurer: dict[str, object] | None = None


# --------------------------------------------------------------------------- Phase 8: simulated insurer

class SimulatedInsurerCreateRequest(BaseModel):
    provider_id: UUID
    code: str = Field(min_length=2, max_length=50, pattern=r"^[A-Z0-9-]+$")
    name: str = Field(min_length=2, max_length=180)
    rules: dict[str, object] = Field(default_factory=dict)
    is_active: bool = True


class SimulatedInsurerUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=180)
    rules: dict[str, object] | None = None
    is_active: bool | None = None


class SimulatedInsurerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    provider_id: UUID
    code: str
    name: str
    rules: dict[str, object]
    rules_version: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class InsurerRequestedDocument(BaseModel):
    document_type: str = Field(min_length=1, max_length=80)
    reason: str | None = Field(default=None, max_length=300)


class InsurerManualDecisionRequest(BaseModel):
    decision: str = Field(pattern=r"^(APPROVED|REJECTED|ADDITIONAL_INFORMATION_REQUIRED)$")
    reason: str = Field(min_length=5, max_length=2000)
    approved_amount: int | None = Field(default=None, ge=1)
    conditions: list[str] = Field(default_factory=list, max_length=20)
    missing_requirements: list[InsurerRequestedDocument] = Field(default_factory=list, max_length=20)


# ---------------------------------------------------------------- Phase 9: discharge management
class ClinicalNoteCreateRequest(BaseModel):
    note_type: ClinicalNoteType
    content: str = Field(min_length=3, max_length=8000)


class DischargeReadinessRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=2000)


class DischargeReadinessRevokeRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)


class BillingLineItem(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    amount: int = Field(ge=0, le=100_000_000)


class BillingStatementCreateRequest(BaseModel):
    line_items: list[BillingLineItem] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)


class PatientPaymentCreateRequest(BaseModel):
    amount: int = Field(gt=0, le=100_000_000)
    method: PaymentMethod
    reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)


class DischargeRequirementResolveRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=2000)


class DischargeExceptionRequest(BaseModel):
    code: str = Field(min_length=3, max_length=80)
    reason: str = Field(min_length=10, max_length=2000)


class DischargeCompleteRequest(BaseModel):
    administrative_notes: str | None = Field(default=None, max_length=4000)


class DischargePolicyUpdateRequest(BaseModel):
    rules: dict[str, object]
