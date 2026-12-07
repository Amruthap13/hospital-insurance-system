"""Deterministic simulated insurer (Phase 8). Development simulation only; no AI.

The simulated insurer is the only authority for a simulated insurance decision:

* ``decide`` is a pure function of a submission's snapshotted inputs and the insurer's
  configured rules. The same inputs always produce the same decision, and every rule
  records its outcome and a plain-language explanation.
* No LLM or LangGraph agent can create a decision. The agents' write guard does not allow
  ``InsurerSubmission`` or ``InsurerDecision``, and only staff endpoints call this module.
* Submissions and decisions are append-only (ORM listeners plus PostgreSQL triggers).

Rule precedence when several rules fire: REJECTED > ADDITIONAL_INFORMATION_REQUIRED >
MANUAL_REVIEW > APPROVED.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db.models import (
    Admission, AdmissionStatus, ApplicationStatus, Document, DocumentStatus, EligibilityCheck, EligibilityStatus,
    InsuranceApplication, InsuranceApplicationHistory, InsurerDecision, InsurerDecisionSource, InsurerDecisionType,
    InsurerSubmission, Notification, SimulatedInsurer, User,
)
from app.services.application_state import document_matches_requirement, normalize_document_type
from app.services.eligibility import evaluate_application_eligibility

ENGINE_VERSION = "simulated-insurer-1.0"
NOTIFICATION_TYPE = "INSURER_DECISION"
DECISION_PRECEDENCE = (InsurerDecisionType.REJECTED, InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED, InsurerDecisionType.MANUAL_REVIEW)
RULE_OUTCOME_DECISION = {"REJECT": InsurerDecisionType.REJECTED, "REQUEST_INFORMATION": InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED, "MANUAL_REVIEW": InsurerDecisionType.MANUAL_REVIEW}
DECISION_APPLICATION_STATUS = {
    InsurerDecisionType.APPROVED: ApplicationStatus.APPROVED,
    InsurerDecisionType.REJECTED: ApplicationStatus.REJECTED,
    InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED: ApplicationStatus.INFORMATION_REQUIRED,
    InsurerDecisionType.MANUAL_REVIEW: ApplicationStatus.UNDER_REVIEW,
}
FINAL_DECISIONS = frozenset({InsurerDecisionType.APPROVED, InsurerDecisionType.REJECTED})
MANUAL_OUTCOMES = frozenset({InsurerDecisionType.APPROVED, InsurerDecisionType.REJECTED, InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED})
FIRST_SUBMISSION_STATUSES = frozenset({ApplicationStatus.SUBMITTED, ApplicationStatus.UNDER_REVIEW})


# --------------------------------------------------------------------------- configuration

class AdditionalDocumentRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    above_amount: int = Field(ge=0)
    document_type: str = Field(min_length=1, max_length=80)
    reason: str | None = Field(default=None, max_length=300)


class BillAmountCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: str = Field(default="HOSPITAL_BILL", min_length=1, max_length=80)
    field: str = Field(default="bill_amount", min_length=1, max_length=80)
    tolerance_percent: float = Field(default=0, ge=0, le=100)


class InsurerRules(BaseModel):
    """Validated, deterministic decision-engine configuration for one simulated insurer."""
    model_config = ConfigDict(extra="forbid")
    auto_approve_limit: int | None = Field(default=None, ge=0, description="Requested amounts above this go to manual review.")
    co_payment_percent: float = Field(default=0, ge=0, lt=100, description="Patient share deducted from an approved amount.")
    excluded_admission_reasons: list[str] = Field(default_factory=list, description="Admission reasons (substring, case-insensitive) that are rejected.")
    apply_package_exclusions: bool = Field(default=True, description="Also reject admissions matching the package's configured exclusions.")
    manual_review_admission_reasons: list[str] = Field(default_factory=list, description="Admission reasons that always need manual review.")
    required_extracted_fields: dict[str, list[str]] = Field(default_factory=dict, description="Document type -> fields that must be readable in the verified document.")
    additional_documents: list[AdditionalDocumentRule] = Field(default_factory=list)
    bill_amount_check: BillAmountCheck | None = None
    max_submissions: int = Field(default=3, ge=1, le=20)
    standard_conditions: list[str] = Field(default_factory=list)


DEFAULT_RULES = InsurerRules(
    auto_approve_limit=50_000, co_payment_percent=10, excluded_admission_reasons=["cosmetic"],
    manual_review_admission_reasons=["experimental"], required_extracted_fields={"HOSPITAL_BILL": ["bill_amount"]},
    additional_documents=[AdditionalDocumentRule(above_amount=20_000, document_type="DIAGNOSTIC_REPORT", reason="Claims above 20000 need a diagnostic report")],
    bill_amount_check=BillAmountCheck(tolerance_percent=5),
    standard_conditions=["SIMULATED decision for development only", "Subject to final bill audit"],
)


# --------------------------------------------------------------------------- decision engine

@dataclass(frozen=True)
class DecisionOutcome:
    decision: InsurerDecisionType
    reason: str
    approved_amount: int | None
    conditions: list[str] = field(default_factory=list)
    missing_requirements: list[dict[str, Any]] = field(default_factory=list)
    rule_results: list[dict[str, Any]] = field(default_factory=list)


def approvable_amount(requested_amount: int, rules: InsurerRules) -> int:
    """Requested amount minus the patient co-payment, in whole currency units (rounded down)."""
    basis_points = round(rules.co_payment_percent * 100)
    return requested_amount * (10_000 - basis_points) // 10_000


def _parse_amount(value: Any) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def decide(inputs: dict[str, Any], rules: InsurerRules) -> DecisionOutcome:
    """Pure, deterministic decision for one submission's snapshotted inputs."""
    results: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []

    def result(rule: str, outcome: str, explanation: str) -> None:
        results.append({"rule": rule, "outcome": outcome, "explanation": explanation})

    def request(item: dict[str, Any]) -> None:
        key = (item["code"], item["document_type"], item.get("field"))
        if key not in {(m["code"], m["document_type"], m.get("field")) for m in missing}:
            missing.append(item)

    requested = int(inputs["requested_amount"])
    reason_text = str(inputs.get("admission_reason") or "").lower()
    documents: dict[str, dict[str, Any]] = inputs.get("documents", {})

    number, limit = int(inputs["submission_number"]), rules.max_submissions
    if number > limit:
        result("MAX_SUBMISSIONS", "REJECT", f"Submission {number} exceeds the insurer's limit of {limit} submissions per application.")
    else:
        result("MAX_SUBMISSIONS", "PASS", f"Submission {number} of at most {limit}.")

    coverage = int(inputs["coverage_limit"])
    if requested > coverage:
        result("COVERAGE_LIMIT", "REJECT", f"Requested amount {requested} exceeds the package coverage limit of {coverage}.")
    else:
        result("COVERAGE_LIMIT", "PASS", f"Requested amount {requested} is within the coverage limit of {coverage}.")

    exclusions = list(rules.excluded_admission_reasons) + (list(inputs.get("package_exclusions", [])) if rules.apply_package_exclusions else [])
    matched = sorted({term for term in exclusions if term and term.lower() in reason_text})
    if matched:
        result("EXCLUSIONS", "REJECT", "The admission reason matches excluded condition(s): " + ", ".join(matched) + ".")
    else:
        result("EXCLUSIONS", "PASS", "The admission reason matches no excluded condition.")

    for doc_type, fields in sorted(rules.required_extracted_fields.items()):
        document = documents.get(normalize_document_type(doc_type))
        if document is None:
            request({"code": "DOCUMENT_REQUIRED", "document_type": doc_type, "reason": f"A verified {doc_type} is required."})
            result("REQUIRED_FIELDS", "REQUEST_INFORMATION", f"No verified {doc_type} was submitted.")
            continue
        unreadable = [name for name in fields if not str((document.get("fields") or {}).get(name) or "").strip()]
        for name in unreadable:
            request({"code": "DOCUMENT_FIELD_UNREADABLE", "document_type": doc_type, "document_id": document["document_id"], "field": name,
                     "reason": f"The {name.replace('_', ' ')} could not be read from the {doc_type}; upload a clearer copy."})
        if unreadable:
            result("REQUIRED_FIELDS", "REQUEST_INFORMATION", f"{doc_type} is missing readable field(s): {', '.join(unreadable)}.")
        else:
            result("REQUIRED_FIELDS", "PASS", f"{doc_type} contains every required field.")

    for rule in rules.additional_documents:
        if requested > rule.above_amount and normalize_document_type(rule.document_type) not in documents:
            request({"code": "DOCUMENT_REQUIRED", "document_type": rule.document_type,
                     "reason": rule.reason or f"Claims above {rule.above_amount} require a verified {rule.document_type}."})
            result("ADDITIONAL_DOCUMENTS", "REQUEST_INFORMATION", f"Claims above {rule.above_amount} require a verified {rule.document_type}.")
        else:
            result("ADDITIONAL_DOCUMENTS", "PASS", f"{rule.document_type} rule (claims above {rule.above_amount}) is satisfied.")

    review_terms = sorted({term for term in rules.manual_review_admission_reasons if term and term.lower() in reason_text})
    if review_terms:
        result("MANUAL_REVIEW_CONDITIONS", "MANUAL_REVIEW", "The admission reason requires manual insurer review: " + ", ".join(review_terms) + ".")

    if rules.auto_approve_limit is not None:
        if requested > rules.auto_approve_limit:
            result("AUTO_APPROVE_LIMIT", "MANUAL_REVIEW", f"Requested amount {requested} is above the automatic approval limit of {rules.auto_approve_limit}.")
        else:
            result("AUTO_APPROVE_LIMIT", "PASS", f"Requested amount {requested} is within the automatic approval limit of {rules.auto_approve_limit}.")

    check = rules.bill_amount_check
    if check is not None:
        bill = documents.get(normalize_document_type(check.document_type))
        billed = _parse_amount((bill.get("fields") or {}).get(check.field)) if bill else None
        if bill is None or billed is None:
            if bill is not None:
                request({"code": "DOCUMENT_FIELD_UNREADABLE", "document_type": check.document_type, "document_id": bill["document_id"], "field": check.field,
                         "reason": f"The billed amount could not be read from the {check.document_type}; upload a clearer copy."})
            else:
                request({"code": "DOCUMENT_REQUIRED", "document_type": check.document_type, "reason": f"A verified {check.document_type} is required to check the billed amount."})
            result("BILL_AMOUNT", "REQUEST_INFORMATION", f"The billed amount could not be determined from a verified {check.document_type}.")
        elif requested > billed * (1 + check.tolerance_percent / 100):
            result("BILL_AMOUNT", "MANUAL_REVIEW", f"Requested amount {requested} exceeds the billed amount {billed:g} by more than {check.tolerance_percent:g}%.")
        else:
            result("BILL_AMOUNT", "PASS", f"Requested amount {requested} is consistent with the billed amount {billed:g}.")

    fired = {RULE_OUTCOME_DECISION[item["outcome"]] for item in results if item["outcome"] in RULE_OUTCOME_DECISION}
    decision = next((candidate for candidate in DECISION_PRECEDENCE if candidate in fired), InsurerDecisionType.APPROVED)
    if decision == InsurerDecisionType.APPROVED:
        amount = approvable_amount(requested, rules)
        conditions = ([f"Patient co-payment of {rules.co_payment_percent:g}% ({requested - amount})"] if amount != requested else []) + list(rules.standard_conditions)
        return DecisionOutcome(decision, f"All {len(results)} configured insurer rules passed.", amount, conditions, [], results)
    outcome_code = next(code for code, value in RULE_OUTCOME_DECISION.items() if value == decision)
    reason = " ".join(item["explanation"] for item in results if item["outcome"] == outcome_code)
    return DecisionOutcome(decision, reason, None, [], missing if decision == InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED else [], results)


# --------------------------------------------------------------------------- read helpers

class SubmissionRefused(Exception):
    """Preconditions for a submission are not met. ``persist`` keeps the eligibility record."""

    def __init__(self, blockers: list[dict[str, str]], *, persist: bool = False) -> None:
        super().__init__("; ".join(item["message"] for item in blockers))
        self.blockers = blockers
        self.persist = persist


class ManualDecisionRefused(Exception):
    pass


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _value(item: Any) -> str:
    return item.value if hasattr(item, "value") else str(item)


def insurer_for_application(db: Session, application: InsuranceApplication) -> SimulatedInsurer | None:
    return db.scalar(select(SimulatedInsurer).where(SimulatedInsurer.provider_id == application.package.scheme.provider_id))


def submissions_for(db: Session, application_id: UUID) -> list[InsurerSubmission]:
    return list(db.scalars(select(InsurerSubmission).where(InsurerSubmission.application_id == application_id).order_by(InsurerSubmission.submission_number)).all())


def latest_decision(db: Session, application_id: UUID) -> InsurerDecision | None:
    return db.scalar(select(InsurerDecision).where(InsurerDecision.application_id == application_id)
                     .join(InsurerSubmission, InsurerSubmission.id == InsurerDecision.submission_id)
                     .order_by(InsurerSubmission.submission_number.desc(), InsurerDecision.sequence.desc()).limit(1))


def verified_documents_by_type(application: InsuranceApplication) -> dict[str, Document]:
    """The most recently uploaded VERIFIED document for each normalized document type."""
    latest: dict[str, Document] = {}
    for document in application.documents:
        if DocumentStatus(document.status) != DocumentStatus.VERIFIED:
            continue
        doc_type = document.document_type or (document.requirement.document_type if document.requirement else None)
        key = normalize_document_type(doc_type)
        if key and (key not in latest or _aware(document.uploaded_at) > _aware(latest[key].uploaded_at)):
            latest[key] = document
    return latest


def outstanding_requests(application: InsuranceApplication, decision: InsurerDecision | None) -> list[dict[str, Any]]:
    """Insurer information requests, each marked ``resolved`` once staff have verified new evidence.

    A request is resolved by a VERIFIED document of the requested type that the insurer has not
    yet evaluated: one newer than the document of that type in the submission's input snapshot
    (and never the flagged document itself), or - when the snapshot had no document of that
    type - any verified one, including a copy uploaded earlier but verified only afterwards.
    """
    if decision is None or InsurerDecisionType(decision.decision) != InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED:
        return []
    evaluated = ((decision.submission.inputs or {}).get("documents") or {}) if decision.submission is not None else {}
    items = []
    for item in decision.missing_requirements or []:
        wanted = normalize_document_type(item.get("document_type"))
        baseline = evaluated.get(wanted)
        flagged = {value for value in (item.get("document_id"), (baseline or {}).get("document_id")) if value}
        baseline_time = _aware(datetime.fromisoformat(baseline["uploaded_at"])) if baseline and baseline.get("uploaded_at") else None
        resolved = any(DocumentStatus(doc.status) == DocumentStatus.VERIFIED and str(doc.id) not in flagged
                       and normalize_document_type(doc.document_type or (doc.requirement.document_type if doc.requirement else None)) == wanted
                       and (baseline_time is None or _aware(doc.uploaded_at) > baseline_time)
                       for doc in application.documents)
        items.append({**item, "resolved": resolved})
    return items


def submission_blockers(db: Session, application: InsuranceApplication) -> list[dict[str, str]]:
    """Read-only precondition check shared by the submit endpoint and the workflow agent."""
    blockers: list[dict[str, str]] = []

    def block(code: str, message: str) -> None:
        blockers.append({"code": code, "message": message})

    status = ApplicationStatus(application.status)
    decision = latest_decision(db, application.id)
    decision_type = InsurerDecisionType(decision.decision) if decision else None
    if decision_type in FINAL_DECISIONS or status in {ApplicationStatus.APPROVED, ApplicationStatus.REJECTED}:
        block("FINAL_DECISION_RECORDED", "The insurer has already made a final decision on this application.")
        return blockers
    if decision_type == InsurerDecisionType.MANUAL_REVIEW:
        block("SUBMISSION_IN_PROGRESS", "The current submission is awaiting the insurer's manual review.")
        return blockers
    if decision_type == InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED:
        if status != ApplicationStatus.INFORMATION_REQUIRED:
            block("INVALID_STATUS", "The application is not awaiting additional information.")
        for item in outstanding_requests(application, decision):
            if not item["resolved"]:
                block("INSURER_REQUEST_OUTSTANDING", f"Insurer request not yet resolved: {item.get('reason') or item['document_type']} "
                      f"(a {item['document_type']} the insurer has not yet evaluated must be verified by staff).")
    elif status not in FIRST_SUBMISSION_STATUSES:
        block("NOT_SUBMITTED", "Only applications with status SUBMITTED or UNDER_REVIEW can be sent to the insurer.")

    patient = application.patient
    admission = db.get(Admission, application.admission_id) if application.admission_id else None
    if patient is None:
        block("PATIENT_MISSING", "The application has no patient.")
    if admission is None or admission.patient_id != application.patient_id:
        block("ADMISSION_MISMATCH", "The application must reference an admission belonging to the same patient.")
    elif AdmissionStatus(admission.status) == AdmissionStatus.CANCELLED:
        block("ADMISSION_CANCELLED", "The admission was cancelled.")
    if application.requested_amount is None or application.requested_amount <= 0:
        block("REQUESTED_AMOUNT_MISSING", "A positive requested coverage amount is required.")

    policy, package = application.policy_version, application.package
    service_date = admission.admitted_at.date() if admission is not None else date.today()
    if policy is None or policy.package_id != application.package_id:
        block("POLICY_MISMATCH", "The policy version does not belong to the application's package.")
    elif policy.effective_from > service_date or (policy.effective_to is not None and policy.effective_to < service_date):
        block("POLICY_NOT_APPLICABLE", f"Policy version {policy.version_number} was not in effect on the admission date {service_date.isoformat()}.")
    if not (package.is_active and package.scheme.is_active and package.scheme.provider.is_active):
        block("PACKAGE_INACTIVE", "The package, scheme or provider is inactive.")

    insurer = insurer_for_application(db, application)
    if insurer is None:
        block("NO_SIMULATED_INSURER", "No simulated insurer is configured for this provider.")
    elif not insurer.is_active:
        block("INSURER_INACTIVE", "The simulated insurer for this provider is inactive.")

    for requirement in (policy.document_requirements if policy is not None else []):
        if not requirement.required:
            continue
        matching = [doc for doc in application.documents if document_matches_requirement(doc, requirement)]
        if not matching:
            block("DOCUMENT_MISSING", f"Required document {requirement.document_type} has not been uploaded.")
        elif not any(DocumentStatus(doc.status) == DocumentStatus.VERIFIED for doc in matching):
            block("DOCUMENT_NOT_VERIFIED", f"Required document {requirement.document_type} has not been verified by hospital staff.")

    eligibility = db.scalar(select(EligibilityCheck).where(EligibilityCheck.application_id == application.id).order_by(EligibilityCheck.checked_at.desc()).limit(1))
    if eligibility is None:
        block("ELIGIBILITY_NOT_CHECKED", "Run the deterministic eligibility check before submitting.")
    elif EligibilityStatus(eligibility.status) != EligibilityStatus.ELIGIBLE:
        block("NOT_ELIGIBLE", "The latest eligibility check is not ELIGIBLE: " + "; ".join((eligibility.details or {}).get("reasons", [])))
    return blockers


def decision_inputs(application: InsuranceApplication, admission: Admission, submission_number: int) -> dict[str, Any]:
    documents = {}
    for key, document in sorted(verified_documents_by_type(application).items()):
        extraction = document.extraction
        documents[key] = {"document_id": str(document.id), "document_type": document.document_type, "uploaded_at": _aware(document.uploaded_at).isoformat(),
                          "fields": dict(extraction.fields or {}) if extraction else {}, "missing_fields": list(extraction.missing_fields or []) if extraction else []}
    return {"submission_number": submission_number, "requested_amount": application.requested_amount, "coverage_limit": application.package.coverage_limit,
            "package_exclusions": list(application.package.exclusions or []), "admission_reason": admission.reason,
            "admitted_on": admission.admitted_at.date().isoformat(), "policy_version_id": str(application.policy_version_id), "documents": documents}


# --------------------------------------------------------------------------- write path

def _reference(insurer: SimulatedInsurer, kind: str) -> str:
    return f"{insurer.code}-{kind}-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:8].upper()}"


def _set_status(db: Session, application: InsuranceApplication, status: ApplicationStatus, actor_id: UUID, notes: str) -> None:
    previous = ApplicationStatus(application.status)
    if previous == status:
        return
    application.status = status
    db.add(InsuranceApplicationHistory(application_id=application.id, previous_status=previous, new_status=status, changed_by_user_id=actor_id, notes=notes))


def next_steps(decision: InsurerDecision | None, outstanding: list[dict[str, Any]]) -> list[str]:
    if decision is None:
        return ["Hospital staff will submit your application to the insurer once every required document is verified and eligibility is confirmed."]
    kind = InsurerDecisionType(decision.decision)
    if kind == InsurerDecisionType.APPROVED:
        steps = [f"Your claim was approved for {decision.approved_amount}. Keep your reference number {decision.reference_number}."]
        if decision.conditions:
            steps.append("Conditions: " + "; ".join(decision.conditions) + ".")
        return steps
    if kind == InsurerDecisionType.REJECTED:
        return [f"The insurer rejected the claim: {decision.reason}", "Please contact hospital staff to discuss your options. This is a final decision for this application."]
    if kind == InsurerDecisionType.MANUAL_REVIEW:
        return ["The insurer is reviewing your application manually. No action is needed from you right now."]
    pending = [item for item in outstanding if not item.get("resolved")]
    if not pending:
        return ["All requested information has been provided. Hospital staff will resubmit your application to the insurer."]
    return [f"Upload a new {item['document_type']} on the Documents page: {item.get('reason') or 'requested by the insurer'}" for item in pending] + \
           ["Hospital staff will verify the new documents and resubmit your application."]


def _notify(db: Session, application: InsuranceApplication, decision: InsurerDecision, submitter_id: UUID) -> None:
    kind = InsurerDecisionType(decision.decision)
    label = kind.value.replace("_", " ").title()
    body = " ".join(next_steps(decision, outstanding_requests(application, decision)))
    db.add(Notification(user_id=application.patient.user_id, patient_id=application.patient_id, notification_type=NOTIFICATION_TYPE,
                        title=f"Insurance decision: {label}", body=body))
    if kind in {InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED, InsurerDecisionType.MANUAL_REVIEW}:
        db.add(Notification(user_id=submitter_id, patient_id=application.patient_id, notification_type=NOTIFICATION_TYPE,
                            title=f"Insurer {label.lower()} for application {str(application.id)[:8]}", body=decision.reason))


def _record_decision(db: Session, *, submission: InsurerSubmission, application: InsuranceApplication, insurer: SimulatedInsurer, sequence: int,
                     outcome: DecisionOutcome, source: InsurerDecisionSource, actor_id: UUID, reviewer_id: UUID | None = None) -> InsurerDecision:
    decision = InsurerDecision(submission_id=submission.id, application_id=application.id, insurer_id=insurer.id, sequence=sequence, decision=outcome.decision,
                               reason=outcome.reason, approved_amount=outcome.approved_amount, conditions=list(outcome.conditions),
                               missing_requirements=list(outcome.missing_requirements), rule_results=list(outcome.rule_results),
                               reference_number=_reference(insurer, "DEC"), decided_by=source, reviewer_user_id=reviewer_id, engine_version=ENGINE_VERSION,
                               responded_at=datetime.now(timezone.utc))
    db.add(decision)
    db.flush()
    _set_status(db, application, DECISION_APPLICATION_STATUS[outcome.decision], actor_id,
                f"Simulated insurer decision {outcome.decision.value} ({decision.reference_number})")
    record_audit(db, action="insurer_decision_recorded", entity_type="InsuranceApplication", entity_id=application.id, actor_user_id=actor_id,
                 details={"decision_id": str(decision.id), "decision": outcome.decision.value, "source": source.value, "reference_number": decision.reference_number})
    _notify(db, application, decision, submission.submitted_by_user_id)
    return decision


def submit_application(db: Session, application_id: UUID, *, actor: User) -> tuple[InsurerSubmission, InsurerDecision]:
    """Validate, snapshot, submit and let the deterministic engine decide. Caller commits."""
    application = db.execute(select(InsuranceApplication).where(InsuranceApplication.id == application_id).with_for_update()).scalar_one_or_none()
    if application is None:
        raise LookupError("Insurance application not found")
    blockers = submission_blockers(db, application)
    if blockers:
        raise SubmissionRefused(blockers)
    # Re-evaluate eligibility now so a stale ELIGIBLE result can never be submitted.
    eligibility = evaluate_application_eligibility(db, application, actor_user_id=actor.id, trigger={"source": "INSURER_SUBMISSION"})
    if EligibilityStatus(eligibility.status) != EligibilityStatus.ELIGIBLE:
        raise SubmissionRefused([{"code": "NOT_ELIGIBLE", "message": "Eligibility re-check failed: " + "; ".join(eligibility.details.get("reasons", []))}], persist=True)

    insurer = insurer_for_application(db, application)
    rules = InsurerRules.model_validate(insurer.rules or {})
    previous = submissions_for(db, application.id)
    number = (db.scalar(select(func.max(InsurerSubmission.submission_number)).where(InsurerSubmission.application_id == application.id)) or 0) + 1
    admission = db.get(Admission, application.admission_id)
    submission = InsurerSubmission(application_id=application.id, insurer_id=insurer.id, submission_number=number,
                                   previous_submission_id=previous[-1].id if previous else None, claim_reference=_reference(insurer, "CLM"),
                                   submitted_by_user_id=actor.id, policy_version_id=application.policy_version_id, eligibility_check_id=eligibility.id,
                                   requested_amount=application.requested_amount, inputs=decision_inputs(application, admission, number),
                                   rules_version=insurer.rules_version, rules_snapshot=rules.model_dump(mode="json"), submitted_at=datetime.now(timezone.utc))
    db.add(submission)
    db.flush()
    if application.submitted_at is None:
        application.submitted_at = submission.submitted_at
    record_audit(db, action="insurer_submission_created", entity_type="InsuranceApplication", entity_id=application.id, actor_user_id=actor.id,
                 details={"submission_id": str(submission.id), "submission_number": number, "claim_reference": submission.claim_reference, "rules_version": insurer.rules_version})
    outcome = decide(submission.inputs, rules)
    decision = _record_decision(db, submission=submission, application=application, insurer=insurer, sequence=1, outcome=outcome,
                                source=InsurerDecisionSource.DECISION_ENGINE, actor_id=actor.id)
    return submission, decision


def record_manual_decision(db: Session, submission_id: UUID, *, reviewer: User, decision: InsurerDecisionType, reason: str,
                           approved_amount: int | None, conditions: list[str], missing_requirements: list[dict[str, Any]]) -> InsurerDecision:
    """Resolve a MANUAL_REVIEW on behalf of the simulated insurer's reviewer. Caller commits."""
    submission = db.get(InsurerSubmission, submission_id)
    if submission is None:
        raise LookupError("Insurer submission not found")
    application = db.execute(select(InsuranceApplication).where(InsuranceApplication.id == submission.application_id).with_for_update()).scalar_one()
    current = latest_decision(db, application.id)
    if current is None or current.submission_id != submission.id or InsurerDecisionType(current.decision) != InsurerDecisionType.MANUAL_REVIEW:
        raise ManualDecisionRefused("Only the latest submission awaiting manual review can receive a manual decision")
    if decision not in MANUAL_OUTCOMES:
        raise ManualDecisionRefused("A manual review must end in APPROVED, REJECTED or ADDITIONAL_INFORMATION_REQUIRED")
    if len(reason.strip()) < 5:
        raise ManualDecisionRefused("A decision reason is required")
    rules = InsurerRules.model_validate(submission.rules_snapshot or {})
    ceiling = approvable_amount(submission.requested_amount, rules)
    if decision == InsurerDecisionType.APPROVED:
        if approved_amount is None or not 0 < approved_amount <= ceiling:
            raise ManualDecisionRefused(f"Approved amount must be between 1 and {ceiling} (requested amount after co-payment)")
        conditions = list(conditions) + [c for c in rules.standard_conditions if c not in conditions]
    else:
        approved_amount = None
    if decision == InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED:
        if not missing_requirements:
            raise ManualDecisionRefused("List the additional information the insurer requires")
        missing_requirements = [{"code": "DOCUMENT_REQUIRED", "document_type": item["document_type"], "reason": item.get("reason") or f"Insurer requested a {item['document_type']}."}
                                for item in missing_requirements]
    else:
        missing_requirements = []
    outcome = DecisionOutcome(decision, reason.strip(), approved_amount, conditions if decision == InsurerDecisionType.APPROVED else [], missing_requirements,
                              [{"rule": "MANUAL_REVIEW", "outcome": decision.value, "explanation": "Decision recorded by the simulated insurer's manual reviewer."}])
    sequence = max(item.sequence for item in submission.decisions) + 1
    record = _record_decision(db, submission=submission, application=application, insurer=submission.insurer, sequence=sequence, outcome=outcome,
                              source=InsurerDecisionSource.MANUAL_REVIEWER, actor_id=reviewer.id, reviewer_id=reviewer.id)
    record_audit(db, action="insurer_manual_decision_recorded", entity_type="InsurerSubmission", entity_id=submission.id, actor_user_id=reviewer.id,
                 details={"decision": decision.value, "decision_id": str(record.id)})
    return record


# --------------------------------------------------------------------------- presentation

def decision_view(decision: InsurerDecision, *, internal: bool) -> dict[str, Any]:
    view = {"id": str(decision.id), "sequence": decision.sequence, "decision": _value(decision.decision), "reason": decision.reason,
            "approved_amount": decision.approved_amount, "conditions": list(decision.conditions or []),
            "missing_requirements": list(decision.missing_requirements or []), "reference_number": decision.reference_number,
            "decided_by": _value(decision.decided_by), "responded_at": _aware(decision.responded_at).isoformat(),
            "rule_results": [{"rule": item["rule"], "outcome": item["outcome"], "explanation": item["explanation"]} for item in decision.rule_results or []]}
    if internal:
        view.update({"engine_version": decision.engine_version, "reviewer_user_id": str(decision.reviewer_user_id) if decision.reviewer_user_id else None})
    return view


def submission_view(submission: InsurerSubmission, *, internal: bool) -> dict[str, Any]:
    view = {"id": str(submission.id), "submission_number": submission.submission_number, "claim_reference": submission.claim_reference,
            "insurer_name": submission.insurer.name, "requested_amount": submission.requested_amount,
            "submitted_at": _aware(submission.submitted_at).isoformat(),
            "previous_submission_id": str(submission.previous_submission_id) if submission.previous_submission_id else None,
            "decisions": [decision_view(item, internal=internal) for item in submission.decisions]}
    if internal:
        view.update({"submitted_by_user_id": str(submission.submitted_by_user_id), "eligibility_check_id": str(submission.eligibility_check_id),
                     "rules_version": submission.rules_version, "rules_snapshot": submission.rules_snapshot, "inputs": submission.inputs})
    return view


def insurer_summary(db: Session, application: InsuranceApplication) -> dict[str, Any]:
    """Patient-safe summary of the simulated insurer state for one application."""
    submissions = submissions_for(db, application.id)
    decision = latest_decision(db, application.id)
    outstanding = outstanding_requests(application, decision)
    insurer = insurer_for_application(db, application)
    if not submissions:
        state = "NOT_SUBMITTED"
    else:
        kind = InsurerDecisionType(decision.decision)
        state = {InsurerDecisionType.MANUAL_REVIEW: "IN_REVIEW", InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED: "INFORMATION_REQUESTED"}.get(kind, "COMPLETED")
    return {"submission_status": state, "insurer_name": insurer.name if insurer else None, "submission_count": len(submissions),
            "claim_reference": submissions[-1].claim_reference if submissions else None,
            "submitted_at": _aware(submissions[-1].submitted_at).isoformat() if submissions else None,
            "decision": _value(decision.decision) if decision else None, "decision_reason": decision.reason if decision else None,
            "approved_amount": decision.approved_amount if decision else None, "conditions": list(decision.conditions or []) if decision else [],
            "reference_number": decision.reference_number if decision else None,
            "responded_at": _aware(decision.responded_at).isoformat() if decision else None,
            "additional_requirements": outstanding, "next_steps": next_steps(decision, outstanding)}
