"""Deterministic insurance eligibility evaluation.

This is ordinary backend code, not AI. It is used by the administrator eligibility
endpoint and by the insurance workflow agent, which may only *invoke* it after every
required document has a human decision. Eligibility is never insurer approval.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db.models import Admission, AdmissionStatus,EligibilityCheck, EligibilityStatus, InsuranceApplication
from app.services.application_state import missing_requirements


def evaluate_application_eligibility(db: Session, application: InsuranceApplication, *, actor_user_id: UUID, trigger: dict[str, Any] | None = None) -> EligibilityCheck:
    """Evaluate configured rules, persist an EligibilityCheck, and queue an audit event.

    The caller owns the transaction (this function flushes but never commits).
    """
    patient = application.patient
    admission = db.get(Admission, application.admission_id) if application.admission_id else None
    reasons: list[str] = []
    rules_checked: list[dict[str, object]] = []
    today = date.today()
    age = today.year - patient.date_of_birth.year - ((today.month, today.day) < (patient.date_of_birth.month, patient.date_of_birth.day))

    policy = application.policy_version
    if policy.effective_from > today or (policy.effective_to is not None and policy.effective_to < today):
        reasons.append("The selected policy version is not valid on the evaluation date")
    if admission is None or admission.status != AdmissionStatus.ADMITTED:
        reasons.append("An active admission is required")
    elif application.package.waiting_period_days > 0:
        elapsed_days = (today - admission.admitted_at.date()).days
        if elapsed_days < application.package.waiting_period_days:
            reasons.append(f"Waiting period of {application.package.waiting_period_days} days has not elapsed")
    if application.requested_amount is None:
        reasons.append("Requested coverage amount is required")
    elif application.requested_amount > application.package.coverage_limit:
        reasons.append(f"Requested coverage amount exceeds the package limit of {application.package.coverage_limit}")

    required_fields = (application.package.applicable_conditions or {}).get("required_fields", [])
    available_fields = {"patient_id": application.patient_id, "admission_id": application.admission_id,
                        "package_id": application.package_id, "policy_version_id": application.policy_version_id,
                        "requested_amount": application.requested_amount}
    for field in required_fields if isinstance(required_fields, list) else []:
        if not available_fields.get(str(field)):
            reasons.append(f"Required application information is missing: {field}")
    for requirement in missing_requirements(policy.document_requirements, application.documents):
        reasons.append(f"Mandatory document is missing: {requirement.document_type}")

    def evaluate(rule_type: str, value: object, description: str) -> None:
        passed = True
        reason = description
        if rule_type == "MIN_AGE": passed = age >= int(value); reason = f"Patient age {age} is {'at least' if passed else 'below'} {value}"
        elif rule_type == "MAX_AGE": passed = age <= int(value); reason = f"Patient age {age} is {'within' if passed else 'above'} maximum {value}"
        elif rule_type == "PATIENT_ACTIVE": passed = bool(patient.user.is_active); reason = "Patient account is active" if passed else "Patient account is inactive"
        elif rule_type == "ADMISSION_REQUIRED": passed = admission is not None and admission.status == AdmissionStatus.ADMITTED; reason = "Active admission is present" if passed else "An active admission is required"
        elif rule_type == "ADMISSION_REASON_CONTAINS": passed = admission is not None and str(value).lower() in admission.reason.lower(); reason = "Admission reason matches policy" if passed else "Admission reason does not match policy"
        else:
            passed = False
            reason = f"Unsupported rule type: {rule_type}"
        rules_checked.append({"rule_type": rule_type, "description": description, "passed": passed, "reason": reason})
        if not passed: reasons.append(reason)

    for rule in policy.rules:
        value = rule.rule_value.get("value", rule.rule_value.get("years", rule.rule_value.get("text", ""))) if rule.rule_value else ""
        evaluate(rule.rule_type, value, rule.description)
    conditions = application.package.scheme.eligibility_conditions or {}
    if "min_age" in conditions: evaluate("MIN_AGE", conditions["min_age"], "Scheme minimum age")
    if "max_age" in conditions: evaluate("MAX_AGE", conditions["max_age"], "Scheme maximum age")
    if "admission_reason_contains" in conditions: evaluate("ADMISSION_REASON_CONTAINS", conditions["admission_reason_contains"], "Scheme admission reason requirement")

    details: dict[str, Any] = {"eligible": not reasons, "reasons": reasons, "rules_checked": rules_checked, "evaluated_at": datetime.now(timezone.utc).isoformat()}
    if trigger:
        details["trigger"] = trigger
    result = EligibilityCheck(application_id=application.id, patient_id=patient.id, checked_by_user_id=actor_user_id,
                              status=EligibilityStatus.ELIGIBLE if not reasons else EligibilityStatus.INELIGIBLE, details=details)
    db.add(result)
    record_audit(db, action="insurance_eligibility_checked", entity_type="InsuranceApplication", entity_id=application.id, actor_user_id=actor_user_id,
                 details={"trigger": trigger["source"]} if trigger and "source" in trigger else None)
    db.flush()
    return result
