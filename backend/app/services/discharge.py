"""Phase 9 discharge management: clinical readiness, administrative validation and final discharge.

Separation of authority
-----------------------
* **Assigned doctors** write clinical records (final diagnosis, treatment summary, discharge
  recommendations, summary and instructions) and mark *their* treatments ready for discharge.
  A patient is clinically ready when every open treatment of the admission is
  ``READY_FOR_DISCHARGE``.
* **Administrators** record billing statements and patient payments, resolve administrative
  requirements, authorize exceptions and complete the final discharge.
* **Insurance** decides who pays, never whether the patient is clinically fit to leave. Its effect
  on discharge is configured per insurer outcome (see ``DischargeRules.insurance_outcomes``):
  ``COVERED`` applies the approved amount to the bill, ``SELF_PAY`` makes the patient responsible
  for the bill, and ``EXCEPTION_REQUIRED`` needs an administrator's documented exception (for
  example, discharging while the insurer's manual review is still pending).
* **Exceptions** can override billing, insurance and administrative requirements (as the policy
  allows) but never clinical ones: only a doctor can make a patient clinically ready.
* **No AI agent** may write any of these records: they are absent from every agent write allow-list.

Every clinical note, billing statement, payment, discharge event, treatment-status change and
discharge record is append-only (ORM listeners and PostgreSQL triggers).
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db.models import (
    Admission, AdmissionStatus, BillingStatement, ClinicalNote, ClinicalNoteType, Discharge, DischargeEvent,
    DischargeEventType, DischargePolicy, DischargeState, DischargeStatus, Doctor, DoctorPatientAssignment, Document,
    InsuranceApplication, InsurerDecisionType, Notification, PatientPayment, PaymentMethod, Treatment, TreatmentStatus,
    TreatmentStatusHistory, User, UserRole,
)
from app.services.simulated_insurer import latest_decision, submissions_for

NOTIFICATION_TYPE = "DISCHARGE"
POLICY_CODE = "DEFAULT"

DOCTOR_NOTE_TYPES = frozenset(set(ClinicalNoteType) - {ClinicalNoteType.TREATMENT_REVISION})
PATIENT_VISIBLE_NOTE_TYPES = (ClinicalNoteType.FINAL_DIAGNOSIS, ClinicalNoteType.TREATMENT_SUMMARY, ClinicalNoteType.DISCHARGE_RECOMMENDATION,
                              ClinicalNoteType.DISCHARGE_SUMMARY, ClinicalNoteType.DISCHARGE_INSTRUCTIONS)
INSURANCE_OUTCOMES = ("NO_APPLICATION", "NOT_SUBMITTED", "APPROVED", "REJECTED", "MANUAL_REVIEW", "ADDITIONAL_INFORMATION_REQUIRED")
EXCEPTION_CATEGORIES = ("BILLING", "INSURANCE", "ADMINISTRATIVE")
InsuranceAction = Literal["COVERED", "SELF_PAY", "EXCEPTION_REQUIRED"]


# ---------------------------------------------------------------- configurable rules
class AdministrativeRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,59}$")
    description: str = Field(min_length=3, max_length=300)


def _default_insurance_outcomes() -> dict[str, InsuranceAction]:
    return {"NO_APPLICATION": "SELF_PAY", "NOT_SUBMITTED": "EXCEPTION_REQUIRED", "APPROVED": "COVERED", "REJECTED": "SELF_PAY",
            "MANUAL_REVIEW": "EXCEPTION_REQUIRED", "ADDITIONAL_INFORMATION_REQUIRED": "EXCEPTION_REQUIRED"}


class DischargeRules(BaseModel):
    """Discharge business rules. Clinical requirements can never be waived by an exception."""
    model_config = ConfigDict(extra="forbid")
    required_clinical_notes: list[ClinicalNoteType] = Field(default_factory=lambda: [
        ClinicalNoteType.FINAL_DIAGNOSIS, ClinicalNoteType.TREATMENT_SUMMARY, ClinicalNoteType.DISCHARGE_INSTRUCTIONS])
    require_discharge_summary: bool = True
    require_billing_statement: bool = True
    require_settled_balance: bool = True
    insurance_outcomes: dict[str, InsuranceAction] = Field(default_factory=_default_insurance_outcomes)
    administrative_requirements: list[AdministrativeRequirement] = Field(default_factory=lambda: [
        AdministrativeRequirement(code="PHARMACY_CLEARANCE", description="Discharge medication dispensed and reconciled by pharmacy"),
        AdministrativeRequirement(code="BELONGINGS_RETURNED", description="Valuables and belongings returned to the patient"),
    ])
    exception_categories: list[Literal["BILLING", "INSURANCE", "ADMINISTRATIVE"]] = Field(default_factory=lambda: list(EXCEPTION_CATEGORIES))

    @field_validator("required_clinical_notes")
    @classmethod
    def _clinical_notes(cls, value: list[ClinicalNoteType]) -> list[ClinicalNoteType]:
        if ClinicalNoteType.TREATMENT_REVISION in value:
            raise ValueError("TREATMENT_REVISION is written by the system and cannot be required")
        if len(set(value)) != len(value):
            raise ValueError("required_clinical_notes must not repeat a note type")
        return value

    @field_validator("insurance_outcomes")
    @classmethod
    def _insurance(cls, value: dict[str, InsuranceAction]) -> dict[str, InsuranceAction]:
        if set(value) != set(INSURANCE_OUTCOMES):
            raise ValueError(f"insurance_outcomes must define exactly: {', '.join(INSURANCE_OUTCOMES)}")
        if any(action == "COVERED" for outcome, action in value.items() if outcome != "APPROVED"):
            raise ValueError("Only an APPROVED insurer decision can be COVERED")
        return value

    @model_validator(mode="after")
    def _unique_requirements(self) -> DischargeRules:
        codes = [item.code for item in self.administrative_requirements]
        if len(set(codes)) != len(codes):
            raise ValueError("administrative requirement codes must be unique")
        return self


class DischargeError(Exception):
    """A refused discharge operation; the API maps it to an HTTP error."""

    def __init__(self, status_code: int, message: str, blockers: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.blockers = blockers or []


def active_policy(db: Session) -> tuple[DischargeRules, int]:
    """The configured rules and their version (0 = built-in defaults, never saved)."""
    row = db.scalar(select(DischargePolicy).where(DischargePolicy.code == POLICY_CODE))
    if row is None:
        return DischargeRules(), 0
    return DischargeRules.model_validate(row.rules), row.rules_version


def update_policy(db: Session, rules: DischargeRules, *, actor: User) -> tuple[DischargeRules, int]:
    row = db.scalar(select(DischargePolicy).where(DischargePolicy.code == POLICY_CODE).with_for_update())
    previous = row.rules if row else None
    payload = rules.model_dump(mode="json")
    if row is None:
        row = DischargePolicy(code=POLICY_CODE, rules=payload, rules_version=1, updated_by_user_id=actor.id)
        db.add(row)
    else:
        row.rules = payload
        row.rules_version += 1
        row.updated_by_user_id = actor.id
    db.flush()
    record_audit(db, action="discharge_policy_updated", entity_type="DischargePolicy", entity_id=row.id, actor_user_id=actor.id,
                 details={"rules_version": row.rules_version, "previous_rules": previous, "rules": payload})
    return rules, row.rules_version


# ---------------------------------------------------------------- read helpers
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value: datetime | None) -> str | None:
    value = _aware(value)
    return value.isoformat() if value else None


def _value(item: Any) -> Any:
    return getattr(item, "value", item)


def _name(user: User | None) -> str | None:
    return f"{user.first_name} {user.last_name}" if user else None


def admission_treatments(db: Session, admission_id: UUID) -> list[Treatment]:
    return list(db.scalars(select(Treatment).where(Treatment.admission_id == admission_id).order_by(Treatment.started_at.nullslast(), Treatment.id)).all())


def clinical_notes(db: Session, admission_id: UUID) -> list[ClinicalNote]:
    return list(db.scalars(select(ClinicalNote).where(ClinicalNote.admission_id == admission_id).order_by(ClinicalNote.created_at, ClinicalNote.id)).all())


def current_notes(notes: list[ClinicalNote]) -> dict[ClinicalNoteType, ClinicalNote]:
    """The latest note of each type; earlier ones remain as superseded history."""
    latest: dict[ClinicalNoteType, ClinicalNote] = {}
    for note in notes:
        latest[ClinicalNoteType(note.note_type)] = note
    return latest


def discharge_events(db: Session, admission_id: UUID) -> list[DischargeEvent]:
    return list(db.scalars(select(DischargeEvent).where(DischargeEvent.admission_id == admission_id).order_by(DischargeEvent.created_at, DischargeEvent.id)).all())


def current_state(admission: Admission, events: list[DischargeEvent]) -> DischargeState:
    if AdmissionStatus(admission.status) == AdmissionStatus.DISCHARGED:
        return DischargeState.DISCHARGED
    return DischargeState(events[-1].state) if events else DischargeState.IN_TREATMENT


def discharge_record(db: Session, admission_id: UUID) -> Discharge | None:
    return db.scalar(select(Discharge).where(Discharge.admission_id == admission_id))


def clinical_readiness(treatments: list[Treatment]) -> tuple[bool, list[Treatment]]:
    """(ready, open treatments not yet ready). Ready needs at least one open treatment, all ready."""
    open_items = [item for item in treatments if TreatmentStatus(item.status) != TreatmentStatus.DISCHARGED]
    pending = [item for item in open_items if TreatmentStatus(item.status) != TreatmentStatus.READY_FOR_DISCHARGE]
    return bool(open_items) and not pending, pending


def insurance_status(db: Session, admission: Admission) -> dict[str, Any]:
    """The insurer outcome that applies to this admission. Eligibility is deliberately not used:
    only an insurer decision can cover a bill."""
    applications = list(db.scalars(select(InsuranceApplication).where(InsuranceApplication.admission_id == admission.id)
                                    .order_by(InsuranceApplication.created_at, InsuranceApplication.id)).all())
    if not applications:
        return {"outcome": "NO_APPLICATION", "application_id": None, "application_status": None, "decision_id": None, "decision_reference": None,
                "claim_reference": None, "approved_amount": None, "decision_reason": None, "conditions": [], "responded_at": None}
    chosen, decision = applications[-1], latest_decision(db, applications[-1].id)
    for application in reversed(applications):  # an approved claim takes precedence over a later, undecided one
        candidate = latest_decision(db, application.id)
        if candidate is not None and InsurerDecisionType(candidate.decision) == InsurerDecisionType.APPROVED:
            chosen, decision = application, candidate
            break
    submissions = submissions_for(db, chosen.id)
    return {"outcome": "NOT_SUBMITTED" if decision is None else _value(decision.decision), "application_id": str(chosen.id),
            "application_status": _value(chosen.status), "decision_id": str(decision.id) if decision else None,
            "decision_reference": decision.reference_number if decision else None,
            "claim_reference": submissions[-1].claim_reference if submissions else None,
            "approved_amount": decision.approved_amount if decision else None, "decision_reason": decision.reason if decision else None,
            "conditions": list(decision.conditions or []) if decision else [], "responded_at": _iso(decision.responded_at) if decision else None}


def billing_status(db: Session, admission: Admission, insurance: dict[str, Any], rules: DischargeRules) -> dict[str, Any]:
    statements = list(db.scalars(select(BillingStatement).where(BillingStatement.admission_id == admission.id).order_by(BillingStatement.version)).all())
    payments = list(db.scalars(select(PatientPayment).where(PatientPayment.admission_id == admission.id).order_by(PatientPayment.received_at, PatientPayment.id)).all())
    statement = statements[-1] if statements else None
    paid = sum(item.amount for item in payments)
    action = rules.insurance_outcomes.get(insurance["outcome"], "EXCEPTION_REQUIRED")
    if statement is None:
        total = covered = responsibility = balance = None
    else:
        total = statement.total_amount
        covered = min(insurance.get("approved_amount") or 0, total) if action == "COVERED" else 0
        responsibility = total - covered
        balance = responsibility - paid
    return {"statement": statement_view(statement) if statement else None, "statement_versions": len(statements), "total_amount": total,
            "insurer_covered_amount": covered, "insurance_action": action, "patient_responsibility": responsibility, "paid_amount": paid,
            "balance": balance, "payments": [payment_view(item) for item in payments]}


# ---------------------------------------------------------------- validation
def evaluate(db: Session, admission: Admission, rules: DischargeRules | None = None, version: int | None = None) -> dict[str, Any]:
    """Evaluate every discharge requirement. Read-only."""
    if rules is None:
        rules, version = active_policy(db)
    treatments = admission_treatments(db, admission.id)
    notes = current_notes(clinical_notes(db, admission.id))
    events = discharge_events(db, admission.id)
    insurance = insurance_status(db, admission)
    billing = billing_status(db, admission, insurance, rules)
    exceptions = {event.code: event for event in events if DischargeEventType(event.event_type) == DischargeEventType.EXCEPTION_AUTHORIZED}  # latest per code
    resolved = {event.code: event for event in events if DischargeEventType(event.event_type) == DischargeEventType.REQUIREMENT_RESOLVED}
    checks: list[dict[str, Any]] = []

    def add(code: str, category: str, label: str, passed: bool, message: str, basis: dict[str, Any] | None = None) -> None:
        waivable = category in rules.exception_categories
        candidate = exceptions.get(code) if waivable and not passed else None
        # An exception waives only the condition it was authorized for: once the condition changes
        # (a corrected bill, a different insurer outcome) it no longer applies and a new one is needed.
        valid = candidate is not None and exception_still_applies(code, (candidate.details or {}).get("basis"), basis or {})
        exception, stale = (candidate, None) if valid else (None, candidate)
        checks.append({"code": code, "category": category, "label": label, "passed": passed, "message": message, "basis": basis or {},
                       "exception_allowed": waivable and not passed and exception is None,
                       "exception": event_view(exception) if exception else None,
                       "stale_exception": event_view(stale) if stale else None, "satisfied": passed or exception is not None})

    status = AdmissionStatus(admission.status)
    add("ADMISSION_ACTIVE", "CLINICAL", "Admission is active", status == AdmissionStatus.ADMITTED,
        "The patient is admitted." if status == AdmissionStatus.ADMITTED else f"The admission is {status.value.lower()}.")
    ready, pending = clinical_readiness(treatments)
    if ready:
        message = "Every treatment on this admission is marked ready for discharge by its doctor."
    elif not [item for item in treatments if TreatmentStatus(item.status) != TreatmentStatus.DISCHARGED]:
        message = "No open treatment is recorded for this admission."
    else:
        message = "Not yet marked ready: " + "; ".join(
            f"{item.diagnosis[:60]} (Dr. {item.doctor.user.last_name}, {_value(item.status).replace('_', ' ').lower()})" for item in pending)
    add("CLINICALLY_READY", "CLINICAL", "Clinically ready", ready, message)
    missing = [item for item in rules.required_clinical_notes if item not in notes]
    add("CLINICAL_RECORDS", "CLINICAL", "Required clinical records", not missing,
        "All required clinical records are recorded." if not missing else "Missing: " + ", ".join(item.value.replace("_", " ").lower() for item in missing) + ".")
    if rules.require_discharge_summary:
        add("DISCHARGE_DOCUMENTATION", "CLINICAL", "Discharge summary", ClinicalNoteType.DISCHARGE_SUMMARY in notes,
            "A discharge summary is recorded." if ClinicalNoteType.DISCHARGE_SUMMARY in notes else "No discharge summary has been written or uploaded.")
    if rules.require_billing_statement:
        add("BILLING_STATEMENT", "BILLING", "Billing statement", billing["statement"] is not None,
            f"Bill version {billing['statement_versions']} recorded: total {billing['total_amount']}." if billing["statement"] else "No billing statement has been recorded.",
            {"statement_versions": billing["statement_versions"]})
    if rules.require_settled_balance:
        if billing["statement"] is None:
            settled, text = not rules.require_billing_statement, "No bill is recorded, so there is no balance to settle." if not rules.require_billing_statement else "The balance cannot be settled before a bill is recorded."
        else:
            settled = billing["balance"] <= 0
            text = (f"Total {billing['total_amount']}, insurer covers {billing['insurer_covered_amount']}, patient paid {billing['paid_amount']}: "
                    + ("settled." if settled else f"{billing['balance']} outstanding."))
        add("BILLING_SETTLED", "BILLING", "Patient balance settled", settled, text,
            {"statement_version": billing["statement_versions"], "balance": billing["balance"]})
    action = rules.insurance_outcomes.get(insurance["outcome"], "EXCEPTION_REQUIRED")
    add("INSURANCE", "INSURANCE", "Insurance information", action != "EXCEPTION_REQUIRED", _insurance_message(insurance, action),
        {"outcome": insurance["outcome"]})
    for requirement in rules.administrative_requirements:
        event = resolved.get(requirement.code)
        add(requirement.code, "ADMINISTRATIVE", requirement.description, event is not None,
            f"Resolved by {_name(_actor(db, event))} on {_iso(event.created_at)[:10]}." if event else "Not yet resolved.")
    blockers = [item for item in checks if not item["satisfied"]]
    return {"admission_id": str(admission.id), "state": current_state(admission, events).value, "clinically_ready": ready,
            "ready": not blockers, "checks": checks, "blockers": blockers, "insurance": insurance, "billing": billing,
            "policy_version": version}


def exception_still_applies(code: str, authorized: dict[str, Any] | None, current: dict[str, Any]) -> bool:
    """Whether an exception authorized under ``authorized`` still covers the ``current`` condition.

    Exceptions recorded without a basis (none exist outside development data) are treated as stale,
    so an administrator re-authorizes them against the current condition."""
    if authorized is None:
        return False
    if code == "BILLING_SETTLED":  # the same bill, and the patient owes no more than when it was waived
        balance, waived = current.get("balance"), authorized.get("balance")
        return (authorized.get("statement_version") == current.get("statement_version") and balance is not None and waived is not None
                and balance <= waived)
    return authorized == current


def _insurance_message(insurance: dict[str, Any], action: str) -> str:
    reference = f" (reference {insurance['decision_reference']})" if insurance.get("decision_reference") else ""
    text = {
        "NO_APPLICATION": "No insurance application is linked to this admission.",
        "NOT_SUBMITTED": "An insurance application exists but has not been decided by the insurer.",
        "APPROVED": f"The insurer approved {insurance.get('approved_amount')}{reference}.",
        "REJECTED": f"The insurer rejected the claim{reference}.",
        "MANUAL_REVIEW": f"The insurer's decision is pending manual review{reference}.",
        "ADDITIONAL_INFORMATION_REQUIRED": f"The insurer requested additional information{reference}.",
    }.get(insurance["outcome"], "Unknown insurance outcome.")
    effect = {"COVERED": " The approved amount is applied to the bill.",
              "SELF_PAY": " The patient is responsible for the bill (self-pay).",
              "EXCEPTION_REQUIRED": " Discharging before the insurer decides needs an authorized exception; clinical readiness is not affected."}[action]
    return text + effect


def _actor(db: Session, event: DischargeEvent | None) -> User | None:
    return db.get(User, event.actor_user_id) if event else None


# ---------------------------------------------------------------- notifications
def _notify(db: Session, user_id: UUID, patient_id: UUID, title: str, body: str) -> None:
    db.add(Notification(user_id=user_id, patient_id=patient_id, notification_type=NOTIFICATION_TYPE, title=title, body=body))


def _active_admins(db: Session) -> list[User]:
    return list(db.scalars(select(User).where(User.role == UserRole.ADMIN, User.is_active.is_(True))).all())


def _treating_doctor_users(db: Session, admission: Admission) -> list[User]:
    users: dict[UUID, User] = {}
    for treatment in admission_treatments(db, admission.id):
        users[treatment.doctor.user_id] = treatment.doctor.user
    return list(users.values())


def _notify_staff(db: Session, admission: Admission, *, actor: User, title: str, body: str, admins: bool = True, doctors: bool = True) -> None:
    recipients: dict[UUID, User] = {}
    if admins:
        recipients.update({user.id: user for user in _active_admins(db)})
    if doctors:
        recipients.update({user.id: user for user in _treating_doctor_users(db, admission)})
    recipients.pop(actor.id, None)
    for user in recipients.values():
        _notify(db, user.id, admission.patient_id, title, body)


# ---------------------------------------------------------------- clinical (assigned doctors)
def _doctor(db: Session, user: User) -> Doctor:
    doctor = db.scalar(select(Doctor).where(Doctor.user_id == user.id))
    if doctor is None:
        raise DischargeError(404, "Doctor profile not found")
    return doctor


def is_assigned(db: Session, doctor: Doctor, patient_id: UUID) -> bool:
    return db.scalar(select(DoctorPatientAssignment.id).where(DoctorPatientAssignment.doctor_id == doctor.id, DoctorPatientAssignment.patient_id == patient_id,
                                                              DoctorPatientAssignment.active.is_(True))) is not None


def require_clinician(db: Session, admission: Admission, user: User) -> Doctor:
    doctor = _doctor(db, user)
    if not is_assigned(db, doctor, admission.patient_id):
        raise DischargeError(403, "Patient is not assigned to this doctor")
    return doctor


def _require_admitted(admission: Admission, action: str) -> None:
    if AdmissionStatus(admission.status) != AdmissionStatus.ADMITTED:
        raise DischargeError(409, f"{action} is only possible while the patient is admitted (admission is {_value(admission.status).lower()})")


def set_treatment_status(db: Session, treatment: Treatment, status: TreatmentStatus, *, actor: User, notes: str | None) -> None:
    """Change a treatment's status and append its history entry (never rewritten)."""
    previous = TreatmentStatus(treatment.status)
    treatment.status = status.value
    now = _now()
    if status == TreatmentStatus.TREATMENT_ONGOING and treatment.started_at is None:
        treatment.started_at = now
    if status == TreatmentStatus.DISCHARGED:
        treatment.completed_at = now
    db.add(TreatmentStatusHistory(treatment_id=treatment.id, previous_status=previous, status=status, changed_by_user_id=actor.id, notes=notes))


def add_clinical_note(db: Session, admission: Admission, *, actor: User, note_type: ClinicalNoteType, content: str,
                      document: Document | None = None) -> ClinicalNote:
    doctor = require_clinician(db, admission, actor)
    _require_admitted(admission, "Adding clinical records")
    if note_type not in DOCTOR_NOTE_TYPES:
        raise DischargeError(422, f"{note_type.value} notes are written by the system")
    previous = current_notes(clinical_notes(db, admission.id)).get(note_type)
    note = ClinicalNote(patient_id=admission.patient_id, admission_id=admission.id, author_user_id=actor.id, author_doctor_id=doctor.id,
                        note_type=note_type.value, content=content.strip(), document_id=document.id if document else None,
                        supersedes_id=previous.id if previous else None)
    db.add(note)
    db.flush()
    record_audit(db, action="clinical_note_recorded", entity_type="ClinicalNote", entity_id=note.id, actor_user_id=actor.id,
                 details={"admission_id": str(admission.id), "note_type": note_type.value, "supersedes_id": str(previous.id) if previous else None,
                          "document_id": str(document.id) if document else None})
    return note


def record_treatment_revision(db: Session, treatment: Treatment, *, actor: User, changes: dict[str, Any]) -> ClinicalNote | None:
    """Keep the values a treatment edit replaces, so earlier clinical records are never lost."""
    replaced = {field: getattr(treatment, field) for field, value in changes.items() if getattr(treatment, field) != value}
    if not replaced:
        return None
    content = "\n".join(f"Previous {field.replace('_', ' ')}: {value}" for field, value in replaced.items())
    note = ClinicalNote(patient_id=treatment.patient_id, admission_id=treatment.admission_id, treatment_id=treatment.id, author_user_id=actor.id,
                        author_doctor_id=treatment.doctor_id, note_type=ClinicalNoteType.TREATMENT_REVISION.value, content=content)
    db.add(note)
    return note


def clinical_record_blockers(db: Session, admission: Admission, rules: DischargeRules) -> list[dict[str, Any]]:
    notes = current_notes(clinical_notes(db, admission.id))
    blockers = []
    missing = [item for item in rules.required_clinical_notes if item not in notes]
    if missing:
        blockers.append({"code": "CLINICAL_RECORDS", "message": "Missing clinical records: " + ", ".join(item.value.replace("_", " ").lower() for item in missing) + "."})
    if rules.require_discharge_summary and ClinicalNoteType.DISCHARGE_SUMMARY not in notes:
        blockers.append({"code": "DISCHARGE_DOCUMENTATION", "message": "Write or upload a discharge summary first."})
    return blockers


def sync_discharge_state(db: Session, admission: Admission, *, actor: User, notes: str | None = None) -> DischargeEvent | None:
    """Record a CLINICALLY_READY or READINESS_REVOKED event when the admission's clinical readiness changes."""
    db.flush()
    events = discharge_events(db, admission.id)
    state = current_state(admission, events)
    ready, _pending = clinical_readiness(admission_treatments(db, admission.id))
    patient_user_id = admission.patient.user_id
    if state == DischargeState.IN_TREATMENT and ready:
        event = DischargeEvent(admission_id=admission.id, patient_id=admission.patient_id, event_type=DischargeEventType.CLINICALLY_READY.value,
                               previous_state=state.value, state=DischargeState.CLINICALLY_READY.value, notes=notes, actor_user_id=actor.id, details={})
        _notify(db, patient_user_id, admission.patient_id, "Ready for discharge",
                "Your care team has confirmed you are clinically ready for discharge. The hospital will now complete billing and administrative steps.")
        _notify_staff(db, admission, actor=actor, title=f"Patient ready for discharge: {_name(admission.patient.user)}",
                      body=f"Admission {str(admission.id)[:8]} ({admission.reason[:80]}) is clinically ready for discharge.")
    elif state == DischargeState.CLINICALLY_READY and not ready:
        event = DischargeEvent(admission_id=admission.id, patient_id=admission.patient_id, event_type=DischargeEventType.READINESS_REVOKED.value,
                               previous_state=state.value, state=DischargeState.IN_TREATMENT.value, notes=notes, actor_user_id=actor.id, details={})
        _notify(db, patient_user_id, admission.patient_id, "Discharge readiness withdrawn",
                "Your care team has withdrawn your discharge readiness while treatment continues.")
        _notify_staff(db, admission, actor=actor, title=f"Discharge readiness withdrawn: {_name(admission.patient.user)}",
                      body=f"Admission {str(admission.id)[:8]} is no longer clinically ready for discharge." + (f" Reason: {notes}" if notes else ""))
    else:
        return None
    db.add(event)
    db.flush()
    return event


def _responsible_treatments(db: Session, admission: Admission, doctor: Doctor, statuses: set[TreatmentStatus]) -> list[tuple[Treatment, bool]]:
    """Treatments this doctor answers for: their own, plus those of doctors no longer assigned to the patient
    (care handover). A doctor who is still assigned keeps sole ownership of their treatments.
    Returns (treatment, handed_over) pairs."""
    result = []
    for item in admission_treatments(db, admission.id):
        if TreatmentStatus(item.status) not in statuses:
            continue
        if item.doctor_id == doctor.id:
            result.append((item, False))
        elif not is_assigned(db, item.doctor, admission.patient_id):
            result.append((item, True))
    return result


def _handover_note(text: str, treatment: Treatment, handed_over: bool) -> str:
    return f"{text} (care handover from Dr. {treatment.doctor.user.last_name})" if handed_over else text


def mark_clinically_ready(db: Session, admission: Admission, *, actor: User, notes: str | None) -> dict[str, Any]:
    doctor = require_clinician(db, admission, actor)
    _require_admitted(admission, "Marking a patient ready for discharge")
    responsible = _responsible_treatments(db, admission, doctor, {TreatmentStatus.ADMITTED, TreatmentStatus.TREATMENT_ONGOING, TreatmentStatus.READY_FOR_DISCHARGE})
    mine = [item for item, _handover in responsible]
    if not mine:
        raise DischargeError(409, "You have no open treatment on this admission to mark ready")
    if any(TreatmentStatus(item.status) == TreatmentStatus.ADMITTED for item in mine):
        raise DischargeError(409, "Start treatment (TREATMENT_ONGOING) before marking it ready for discharge")
    rules, _version = active_policy(db)
    blockers = clinical_record_blockers(db, admission, rules)
    if blockers:
        raise DischargeError(409, "Clinical records required for discharge are incomplete", blockers)
    changed = [(item, handover) for item, handover in responsible if TreatmentStatus(item.status) == TreatmentStatus.TREATMENT_ONGOING]
    if not changed:
        raise DischargeError(409, "Your treatments on this admission are already marked ready for discharge")
    for item, handover in changed:
        set_treatment_status(db, item, TreatmentStatus.READY_FOR_DISCHARGE, actor=actor,
                             notes=_handover_note(notes or "Marked ready for discharge", item, handover))
    event = sync_discharge_state(db, admission, actor=actor, notes=notes)
    record_audit(db, action="clinical_readiness_marked", entity_type="Admission", entity_id=admission.id, actor_user_id=actor.id,
                 details={"treatments": [str(item.id) for item, _handover in changed], "handover_treatments": [str(item.id) for item, handover in changed if handover],
                          "admission_clinically_ready": event is not None})
    return evaluate(db, admission)


def revoke_readiness(db: Session, admission: Admission, *, actor: User, reason: str) -> dict[str, Any]:
    doctor = require_clinician(db, admission, actor)
    _require_admitted(admission, "Withdrawing discharge readiness")
    responsible = _responsible_treatments(db, admission, doctor, {TreatmentStatus.READY_FOR_DISCHARGE})
    mine = [item for item, _handover in responsible]
    if not mine:
        raise DischargeError(409, "None of your treatments on this admission is marked ready for discharge")
    for item, handover in responsible:
        set_treatment_status(db, item, TreatmentStatus.TREATMENT_ONGOING, actor=actor, notes=_handover_note(f"Discharge readiness withdrawn: {reason}", item, handover))
    sync_discharge_state(db, admission, actor=actor, notes=reason)
    record_audit(db, action="clinical_readiness_revoked", entity_type="Admission", entity_id=admission.id, actor_user_id=actor.id,
                 details={"treatments": [str(item.id) for item in mine], "reason": reason})
    return evaluate(db, admission)


# ---------------------------------------------------------------- administrative (admins)
def _event(db: Session, admission: Admission, event_type: DischargeEventType, *, actor: User, code: str | None = None, notes: str | None = None,
           details: dict[str, Any] | None = None) -> DischargeEvent:
    state = current_state(admission, discharge_events(db, admission.id)).value
    event = DischargeEvent(admission_id=admission.id, patient_id=admission.patient_id, event_type=event_type.value, previous_state=state, state=state,
                           code=code, notes=notes, details=details or {}, actor_user_id=actor.id)
    db.add(event)
    db.flush()
    return event


def record_billing_statement(db: Session, admission: Admission, *, actor: User, line_items: list[dict[str, Any]], notes: str | None) -> BillingStatement:
    _require_admitted(admission, "Recording a bill")
    latest = db.scalar(select(BillingStatement).where(BillingStatement.admission_id == admission.id).order_by(BillingStatement.version.desc()).limit(1))
    total = sum(int(item["amount"]) for item in line_items)
    statement = BillingStatement(admission_id=admission.id, patient_id=admission.patient_id, version=(latest.version + 1) if latest else 1,
                                 line_items=[{"description": item["description"], "amount": int(item["amount"])} for item in line_items],
                                 total_amount=total, notes=notes, recorded_by_user_id=actor.id)
    db.add(statement)
    db.flush()
    _event(db, admission, DischargeEventType.BILLING_RECORDED, actor=actor, notes=notes,
           details={"statement_id": str(statement.id), "version": statement.version, "total_amount": total,
                    "supersedes_version": latest.version if latest else None})
    _notify(db, admission.patient.user_id, admission.patient_id, "Hospital bill recorded",
            f"Your hospital bill (version {statement.version}) totals {total}. Any insurer-approved amount is applied before your share.")
    record_audit(db, action="billing_statement_recorded", entity_type="BillingStatement", entity_id=statement.id, actor_user_id=actor.id,
                 details={"admission_id": str(admission.id), "version": statement.version, "total_amount": total})
    return statement


def record_payment(db: Session, admission: Admission, *, actor: User, amount: int, method: PaymentMethod, reference: str | None,
                   notes: str | None) -> PatientPayment:
    _require_admitted(admission, "Recording a payment")
    rules, _version = active_policy(db)
    billing = billing_status(db, admission, insurance_status(db, admission), rules)
    if billing["statement"] is None:
        raise DischargeError(409, "Record the hospital bill before recording patient payments")
    if amount > billing["balance"]:
        raise DischargeError(409, f"Payment of {amount} exceeds the outstanding patient balance of {max(billing['balance'], 0)}")
    payment = PatientPayment(admission_id=admission.id, patient_id=admission.patient_id, amount=amount, method=method.value, reference=reference,
                             notes=notes, recorded_by_user_id=actor.id)
    db.add(payment)
    db.flush()
    _event(db, admission, DischargeEventType.PAYMENT_RECORDED, actor=actor, notes=notes,
           details={"payment_id": str(payment.id), "amount": amount, "method": method.value, "balance_after": billing["balance"] - amount})
    _notify(db, admission.patient.user_id, admission.patient_id, "Payment recorded",
            f"A payment of {amount} ({method.value.replace('_', ' ').lower()}) was recorded. Remaining balance: {billing['balance'] - amount}.")
    record_audit(db, action="patient_payment_recorded", entity_type="PatientPayment", entity_id=payment.id, actor_user_id=actor.id,
                 details={"admission_id": str(admission.id), "amount": amount, "method": method.value})
    return payment


def resolve_requirement(db: Session, admission: Admission, *, actor: User, code: str, notes: str | None) -> DischargeEvent:
    _require_admitted(admission, "Resolving an administrative requirement")
    rules, _version = active_policy(db)
    if code not in {item.code for item in rules.administrative_requirements}:
        raise DischargeError(404, f"{code} is not an administrative requirement of the discharge policy")
    if any(DischargeEventType(item.event_type) == DischargeEventType.REQUIREMENT_RESOLVED and item.code == code for item in discharge_events(db, admission.id)):
        raise DischargeError(409, f"{code} is already resolved")
    event = _event(db, admission, DischargeEventType.REQUIREMENT_RESOLVED, actor=actor, code=code, notes=notes)
    record_audit(db, action="discharge_requirement_resolved", entity_type="Admission", entity_id=admission.id, actor_user_id=actor.id, details={"code": code})
    return event


def authorize_exception(db: Session, admission: Admission, *, actor: User, code: str, reason: str) -> DischargeEvent:
    """Waive one failing non-clinical requirement, with a documented reason. Never clinical readiness."""
    _require_admitted(admission, "Authorizing a discharge exception")
    rules, version = active_policy(db)
    report = evaluate(db, admission, rules, version)
    check = next((item for item in report["checks"] if item["code"] == code), None)
    if check is None:
        raise DischargeError(404, f"{code} is not a discharge requirement")
    if check["category"] == "CLINICAL":
        raise DischargeError(403, "Clinical requirements cannot be waived: only the treating doctor can make a patient clinically ready")
    if check["category"] not in rules.exception_categories:
        raise DischargeError(403, f"The discharge policy does not allow exceptions for {check['category'].lower()} requirements")
    if check["passed"]:
        raise DischargeError(409, f"{code} is already satisfied; no exception is needed")
    if check["exception"] is not None:
        raise DischargeError(409, f"An exception for {code} is already authorized")
    event = _event(db, admission, DischargeEventType.EXCEPTION_AUTHORIZED, actor=actor, code=code, notes=reason,
                   details={"category": check["category"], "requirement": check["message"], "policy_version": version, "basis": check["basis"],
                            "replaces_stale_exception": check["stale_exception"]["id"] if check["stale_exception"] else None})
    _notify_staff(db, admission, actor=actor, doctors=False, title=f"Discharge exception authorized: {code}",
                  body=f"{_name(actor)} waived {code} for {_name(admission.patient.user)}: {reason}")
    record_audit(db, action="discharge_exception_authorized", entity_type="Admission", entity_id=admission.id, actor_user_id=actor.id,
                 details={"code": code, "category": check["category"], "reason": reason, "basis": check["basis"]})
    return event


def _reference() -> str:
    return f"DSC-{_now():%Y%m%d}-{secrets.token_hex(4).upper()}"


def complete_discharge(db: Session, admission_id: UUID, *, actor: User, administrative_notes: str | None) -> Discharge:
    admission = db.scalar(select(Admission).where(Admission.id == admission_id).with_for_update())
    if admission is None:
        raise DischargeError(404, "Admission not found")
    if discharge_record(db, admission.id) is not None or AdmissionStatus(admission.status) == AdmissionStatus.DISCHARGED:
        raise DischargeError(409, "This admission is already discharged", [{"code": "ALREADY_DISCHARGED", "message": "A discharge record already exists."}])
    rules, version = active_policy(db)
    report = evaluate(db, admission, rules, version)
    if not report["ready"]:
        raise DischargeError(409, "Discharge requirements are not satisfied",
                             [{"code": item["code"], "category": item["category"], "message": item["message"]} for item in report["blockers"]])
    notes = current_notes(clinical_notes(db, admission.id))
    events = discharge_events(db, admission.id)
    treatments = admission_treatments(db, admission.id)
    ready_event = next((item for item in reversed(events) if DischargeEventType(item.event_type) == DischargeEventType.CLINICALLY_READY), None)
    doctor = db.scalar(select(Doctor).where(Doctor.user_id == ready_event.actor_user_id)) if ready_event else None
    if doctor is None:
        doctor = treatments[0].doctor
    summary_note = notes.get(ClinicalNoteType.DISCHARGE_SUMMARY)

    def text(kind: ClinicalNoteType) -> str | None:
        return notes[kind].content if kind in notes else None

    insurance, billing = report["insurance"], report["billing"]
    discharge = Discharge(
        patient_id=admission.patient_id, admission_id=admission.id, initiated_by_doctor_id=doctor.id, approved_by_user_id=actor.id,
        discharged_by_user_id=actor.id, status=DischargeStatus.COMPLETED.value, discharged_at=_now(), reference_number=_reference(),
        summary=summary_note.content if summary_note else "No discharge summary required by policy.",
        summary_document_id=summary_note.document_id if summary_note else None,
        final_diagnosis=text(ClinicalNoteType.FINAL_DIAGNOSIS), treatment_summary=text(ClinicalNoteType.TREATMENT_SUMMARY),
        discharge_recommendations=text(ClinicalNoteType.DISCHARGE_RECOMMENDATION), discharge_instructions=text(ClinicalNoteType.DISCHARGE_INSTRUCTIONS),
        insurance_application_id=UUID(insurance["application_id"]) if insurance["application_id"] else None,
        insurance_decision_id=UUID(insurance["decision_id"]) if insurance["decision_id"] else None,
        insurance_decision_reference=insurance["decision_reference"], insurance=insurance, billing=billing,
        validation={"policy_version": version, "rules": rules.model_dump(mode="json"), "checks": report["checks"],
                    "clinical_note_ids": {kind.value: str(note.id) for kind, note in notes.items()}},
        administrative_notes=administrative_notes)
    db.add(discharge)
    admission.status = AdmissionStatus.DISCHARGED.value
    admission.discharged_at = discharge.discharged_at
    for treatment in treatments:
        if TreatmentStatus(treatment.status) == TreatmentStatus.READY_FOR_DISCHARGE:
            set_treatment_status(db, treatment, TreatmentStatus.DISCHARGED, actor=actor, notes=f"Discharged ({discharge.reference_number})")
    db.add(DischargeEvent(admission_id=admission.id, patient_id=admission.patient_id, event_type=DischargeEventType.DISCHARGE_COMPLETED.value,
                          previous_state=report["state"], state=DischargeState.DISCHARGED.value, notes=administrative_notes, actor_user_id=actor.id,
                          details={"reference_number": discharge.reference_number,
                                   "exceptions": [item["code"] for item in report["checks"] if item["exception"]]}))
    db.flush()
    balance = billing["balance"]
    _notify(db, admission.patient.user_id, admission.patient_id, "You have been discharged",
            f"Discharge reference {discharge.reference_number}. Your discharge summary and instructions are available in the patient portal."
            + (f" Outstanding balance: {balance}." if balance and balance > 0 else ""))
    _notify_staff(db, admission, actor=actor, admins=False, title=f"Patient discharged: {_name(admission.patient.user)}",
                  body=f"Admission {str(admission.id)[:8]} was discharged ({discharge.reference_number}).")
    record_audit(db, action="discharge_completed", entity_type="Discharge", entity_id=discharge.id, actor_user_id=actor.id,
                 details={"admission_id": str(admission.id), "reference_number": discharge.reference_number, "policy_version": version,
                          "exceptions": [item["code"] for item in report["checks"] if item["exception"]]})
    return discharge


# ---------------------------------------------------------------- presentation
def note_view(db: Session, note: ClinicalNote) -> dict[str, Any]:
    author = db.get(User, note.author_user_id)
    document = db.get(Document, note.document_id) if note.document_id else None
    return {"id": str(note.id), "note_type": note.note_type, "content": note.content, "document_id": str(note.document_id) if note.document_id else None,
            "document_name": document.file_name if document else None, "supersedes_id": str(note.supersedes_id) if note.supersedes_id else None,
            "treatment_id": str(note.treatment_id) if note.treatment_id else None, "author_name": _name(author), "created_at": _iso(note.created_at)}


def event_view(event: DischargeEvent) -> dict[str, Any]:
    return {"id": str(event.id), "event_type": event.event_type, "previous_state": event.previous_state, "state": event.state, "code": event.code,
            "notes": event.notes, "details": event.details or {}, "actor_user_id": str(event.actor_user_id), "created_at": _iso(event.created_at)}


def statement_view(statement: BillingStatement) -> dict[str, Any]:
    return {"id": str(statement.id), "version": statement.version, "line_items": list(statement.line_items or []), "total_amount": statement.total_amount,
            "notes": statement.notes, "created_at": _iso(statement.created_at)}


def payment_view(payment: PatientPayment) -> dict[str, Any]:
    return {"id": str(payment.id), "amount": payment.amount, "method": payment.method, "reference": payment.reference, "notes": payment.notes,
            "received_at": _iso(payment.received_at)}


def treatment_view(treatment: Treatment) -> dict[str, Any]:
    return {"id": str(treatment.id), "diagnosis": treatment.diagnosis, "treatment_plan": treatment.treatment_plan, "status": treatment.status,
            "doctor_id": str(treatment.doctor_id), "doctor_name": _name(treatment.doctor.user), "started_at": _iso(treatment.started_at),
            "completed_at": _iso(treatment.completed_at),
            "status_history": [{"previous_status": item.previous_status, "status": item.status, "notes": item.notes, "created_at": _iso(item.created_at)}
                               for item in sorted(treatment.status_history, key=lambda entry: (_aware(entry.created_at), str(entry.id)))]}


def discharge_view(db: Session, discharge: Discharge, *, internal: bool) -> dict[str, Any]:
    doctor = db.get(Doctor, discharge.initiated_by_doctor_id)
    document = db.get(Document, discharge.summary_document_id) if discharge.summary_document_id else None
    insurance = discharge.insurance or {}
    view = {"id": str(discharge.id), "admission_id": str(discharge.admission_id), "reference_number": discharge.reference_number,
            "status": discharge.status, "discharged_at": _iso(discharge.discharged_at), "doctor_name": _name(doctor.user) if doctor else None,
            "final_diagnosis": discharge.final_diagnosis, "treatment_summary": discharge.treatment_summary,
            "discharge_recommendations": discharge.discharge_recommendations, "discharge_instructions": discharge.discharge_instructions,
            "summary": discharge.summary, "summary_document_id": str(discharge.summary_document_id) if discharge.summary_document_id else None,
            "summary_document_name": document.file_name if document else None,
            "billing": (discharge.billing or {}) if internal else _patient_billing(discharge.billing or {}),
            "insurance": {key: insurance.get(key) for key in ("outcome", "decision_reference", "claim_reference", "approved_amount", "decision_reason", "conditions")},
            "insurance_decision_reference": discharge.insurance_decision_reference}
    if internal:
        view.update({"patient_id": str(discharge.patient_id), "patient_name": _name(discharge.patient.user),
                     "discharged_by": _name(db.get(User, discharge.discharged_by_user_id)) if discharge.discharged_by_user_id else None,
                     "administrative_notes": discharge.administrative_notes, "validation": discharge.validation or {}, "insurance": insurance})
    return view


def _admission_header(admission: Admission) -> dict[str, Any]:
    return {"admission_id": str(admission.id), "patient_id": str(admission.patient_id), "patient_name": _name(admission.patient.user),
            "medical_record_number": admission.patient.medical_record_number, "reason": admission.reason, "admission_status": admission.status,
            "admitted_at": _iso(admission.admitted_at), "discharged_at": _iso(admission.discharged_at)}


def admin_admission_view(db: Session, admission: Admission) -> dict[str, Any]:
    rules, version = active_policy(db)
    notes = clinical_notes(db, admission.id)
    record = discharge_record(db, admission.id)
    return {**_admission_header(admission), "evaluation": evaluate(db, admission, rules, version),
            "treatments": [treatment_view(item) for item in admission_treatments(db, admission.id)],
            "current_notes": {kind.value: note_view(db, note) for kind, note in current_notes(notes).items()},
            "note_history": [note_view(db, note) for note in notes],
            "events": [event_view(item) for item in discharge_events(db, admission.id)],
            "discharge": discharge_view(db, record, internal=True) if record else None,
            "administrative_requirements": [item.model_dump() for item in rules.administrative_requirements]}


def doctor_admission_view(db: Session, admission: Admission) -> dict[str, Any]:
    report = evaluate(db, admission)
    notes = clinical_notes(db, admission.id)
    record = discharge_record(db, admission.id)
    return {**_admission_header(admission), "state": report["state"], "clinically_ready": report["clinically_ready"],
            "clinical_checks": [item for item in report["checks"] if item["category"] == "CLINICAL"],
            "treatments": [treatment_view(item) for item in admission_treatments(db, admission.id)],
            "current_notes": {kind.value: note_view(db, note) for kind, note in current_notes(notes).items()},
            "note_history": [note_view(db, note) for note in notes],
            "events": [event_view(item) for item in discharge_events(db, admission.id)
                       if DischargeEventType(item.event_type) in {DischargeEventType.CLINICALLY_READY, DischargeEventType.READINESS_REVOKED, DischargeEventType.DISCHARGE_COMPLETED}],
            "discharge": discharge_view(db, record, internal=False) if record else None}


_PATIENT_OUTSTANDING = {
    "BILLING_STATEMENT": "Your final hospital bill is being prepared.",
    "INSURANCE": "Waiting for the insurer's decision on your claim.",
}


def _patient_billing(billing: dict[str, Any]) -> dict[str, Any]:
    """The billing figures a patient sees: staff notes on statements and payments are removed."""
    statement = billing.get("statement")
    return {**billing, "statement": {key: value for key, value in statement.items() if key != "notes"} if statement else None,
            "payments": [{key: value for key, value in item.items() if key != "notes"} for item in billing.get("payments") or []]}


def patient_admission_view(db: Session, admission: Admission) -> dict[str, Any]:
    """What a patient may see about their own admission: no internal identifiers, rules or staff notes."""
    report = evaluate(db, admission)
    notes = current_notes(clinical_notes(db, admission.id))
    record = discharge_record(db, admission.id)
    outstanding: list[str] = []
    if record is None:
        if not report["clinically_ready"]:
            outstanding.append("Your care team has not yet confirmed you are ready for discharge.")
        for item in report["blockers"]:
            if item["category"] == "CLINICAL":
                continue
            if item["code"] == "BILLING_SETTLED":
                balance = report["billing"]["balance"]
                outstanding.append(f"Outstanding balance to settle: {balance}." if balance is not None else "Your final hospital bill is being prepared.")
            elif item["category"] == "ADMINISTRATIVE":
                outstanding.append(f"Pending hospital step: {item['label']}.")
            elif item["code"] in _PATIENT_OUTSTANDING:
                outstanding.append(_PATIENT_OUTSTANDING[item["code"]])
    insurance = report["insurance"]
    billing = _patient_billing(record.billing if record else report["billing"])
    return {"admission_id": str(admission.id), "reason": admission.reason, "admission_status": admission.status,
            "admitted_at": _iso(admission.admitted_at), "discharged_at": _iso(admission.discharged_at), "state": report["state"],
            "clinically_ready": report["clinically_ready"], "discharged": record is not None, "outstanding": list(dict.fromkeys(outstanding)),
            "treatments": [{"diagnosis": item.diagnosis, "status": item.status, "doctor_name": _name(item.doctor.user)} for item in admission_treatments(db, admission.id)],
            "clinical_notes": {kind.value: {"content": notes[kind].content, "document_id": str(notes[kind].document_id) if notes[kind].document_id else None,
                                            "updated_at": _iso(notes[kind].created_at)} for kind in PATIENT_VISIBLE_NOTE_TYPES if kind in notes},
            "billing": {key: billing.get(key) for key in ("statement", "total_amount", "insurer_covered_amount", "patient_responsibility", "paid_amount", "balance", "payments")},
            "insurance": {key: insurance.get(key) for key in ("outcome", "decision_reference", "claim_reference", "approved_amount", "decision_reason", "conditions")}
                         if record is None else discharge_view(db, record, internal=False)["insurance"],
            "discharge": discharge_view(db, record, internal=False) if record else None}


def discharge_queue(db: Session) -> list[dict[str, Any]]:
    rules, version = active_policy(db)
    items = []
    for admission in db.scalars(select(Admission).where(Admission.status == AdmissionStatus.ADMITTED.value).order_by(Admission.admitted_at)).all():
        report = evaluate(db, admission, rules, version)
        items.append({**_admission_header(admission), "state": report["state"], "clinically_ready": report["clinically_ready"], "ready": report["ready"],
                      "blockers": [{"code": item["code"], "category": item["category"], "message": item["message"]} for item in report["blockers"]],
                      "insurance_outcome": report["insurance"]["outcome"], "balance": report["billing"]["balance"]})
    return sorted(items, key=lambda item: (not item["clinically_ready"], not item["ready"]))


def discharge_history(db: Session) -> list[dict[str, Any]]:
    records = db.scalars(select(Discharge).where(Discharge.status == DischargeStatus.COMPLETED.value).order_by(Discharge.discharged_at.desc())).all()
    return [discharge_view(db, item, internal=True) for item in records]
