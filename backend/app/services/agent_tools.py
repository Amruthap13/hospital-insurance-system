"""Authenticated, read-only tools exposed to the patient assistance graph.

Every tool derives the patient from the authenticated ``User`` and never accepts a
patient identifier from the conversation. An ``application_id`` is only honoured when it
belongs to that patient. None of these functions write to the database.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Document, EligibilityCheck, InsuranceApplication, Patient, User
from app.services.application_state import (
    NON_SATISFYING_STATUSES, STATUS_EXPLANATIONS, document_matches_requirement, document_status, latest_decision_reason, satisfying_documents,
)
from app.services.simulated_insurer import insurer_summary
from app.services.knowledge import grounded_answer, search


class PatientProfileMissing(LookupError):
    pass


def _value(item: Any) -> str:
    return item.value if hasattr(item, "value") else str(item)


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _patient(db: Session, user: User) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is None:
        raise PatientProfileMissing("Patient profile not found")
    return patient


def _application(db: Session, user: User, application_id: UUID | None = None) -> InsuranceApplication | None:
    patient = _patient(db, user)
    query = select(InsuranceApplication).where(InsuranceApplication.patient_id == patient.id).order_by(InsuranceApplication.created_at.desc())
    if application_id is not None:
        query = query.where(InsuranceApplication.id == application_id)
    return db.scalar(query)


def _documents(db: Session, user: User, application: InsuranceApplication) -> list[Document]:
    patient = _patient(db, user)
    return list(db.scalars(select(Document).where(Document.application_id == application.id, Document.patient_id == patient.id).order_by(Document.uploaded_at)).all())


def owned_reference_ids(db: Session, user: User) -> set[str]:
    """Identifiers the patient may legitimately mention in a conversation."""
    patient = _patient(db, user)
    ids = {str(patient.id)}
    ids.update(str(item) for item in db.scalars(select(InsuranceApplication.id).where(InsuranceApplication.patient_id == patient.id)))
    ids.update(str(item) for item in db.scalars(select(Document.id).where(Document.patient_id == patient.id)))
    return ids


def owns_application(db: Session, user: User, application_id: UUID) -> bool:
    return _application(db, user, application_id) is not None


def get_patient_profile(db: Session, user: User) -> dict[str, Any]:
    patient = _patient(db, user)
    return {"first_name": user.first_name, "last_name": user.last_name, "email": user.email, "medical_record_number": patient.medical_record_number, "date_of_birth": patient.date_of_birth.isoformat(), "phone": patient.phone, "address": patient.address}


def get_patient_application(db: Session, user: User, application_id: UUID | None = None) -> dict[str, Any] | None:
    application = _application(db, user, application_id)
    if application is None:
        return None
    eligibility = db.scalar(select(EligibilityCheck).where(EligibilityCheck.application_id == application.id).order_by(EligibilityCheck.checked_at.desc()))
    return {
        "id": str(application.id), "status": _value(application.status),
        "provider": application.package.scheme.provider.name, "scheme": application.package.scheme.name, "package": application.package.name,
        "policy_version": application.policy_version.version_number, "policy_version_id": str(application.policy_version_id),
        "requested_amount": application.requested_amount, "created_at": _iso(application.created_at), "submitted_at": _iso(application.submitted_at),
        "history": [{"previous_status": _value(item.previous_status) if item.previous_status else None, "new_status": _value(item.new_status), "changed_at": _iso(item.changed_at)} for item in application.history],
        "latest_eligibility": {"status": _value(eligibility.status), "reasons": list((eligibility.details or {}).get("reasons", [])), "checked_at": _iso(eligibility.checked_at)} if eligibility else None,
        "insurer": insurer_summary(db, application),
    }


def get_submitted_documents(db: Session, user: User, application_id: UUID | None = None) -> list[dict[str, Any]]:
    application = _application(db, user, application_id)
    if application is None:
        return []
    results = []
    for item in _documents(db, user, application):
        status = document_status(item)
        results.append({"id": str(item.id), "file_name": item.file_name, "document_type": item.document_type, "status": status.value,
                        "explanation": STATUS_EXPLANATIONS[status], "reason": latest_decision_reason(item) if status in NON_SATISFYING_STATUSES else None,
                        "uploaded_at": _iso(item.uploaded_at), "resubmission_of_id": str(item.resubmission_of_id) if item.resubmission_of_id else None})
    return results


def get_required_documents(db: Session, user: User, application_id: UUID | None = None) -> list[dict[str, Any]]:
    application = _application(db, user, application_id)
    if application is None:
        return []
    documents = _documents(db, user, application)
    results = []
    for requirement in application.policy_version.document_requirements:
        matches = satisfying_documents(requirement, documents)
        returned = [doc for doc in documents if document_matches_requirement(doc, requirement) and document_status(doc) in NON_SATISFYING_STATUSES]
        results.append({"requirement_id": str(requirement.id), "document_type": requirement.document_type, "description": requirement.description,
                        "required": requirement.required, "satisfied": bool(matches), "returned": bool(returned) and not matches,
                        "satisfied_by": [{"id": str(doc.id), "status": document_status(doc).value} for doc in matches]})
    return results


def get_missing_documents(db: Session, user: User, application_id: UUID | None = None) -> list[dict[str, Any]]:
    return [item for item in get_required_documents(db, user, application_id) if item["required"] and not item["satisfied"]]


def get_document_status(db: Session, user: User, application_id: UUID | None = None) -> list[dict[str, Any]]:
    return get_submitted_documents(db, user, application_id)


def get_rejection_explanations(db: Session, user: User, application_id: UUID | None = None) -> list[dict[str, Any]]:
    return [item for item in get_submitted_documents(db, user, application_id) if item["status"] in {status.value for status in NON_SATISFYING_STATUSES}]


def get_insurance_status(db: Session, user: User, application_id: UUID | None = None) -> dict[str, Any] | None:
    return get_patient_application(db, user, application_id)


def search_insurance_policy(db: Session, user: User, question: str, application_id: UUID | None = None) -> dict[str, Any]:
    """Grounded policy answer limited to configured policy knowledge.

    When the patient has an application, retrieval is restricted to that application's
    policy version so answers and citations describe the patient's own policy.
    """
    application = _application(db, user, application_id)
    policy_version_id = application.policy_version_id if application is not None else None
    results = search(db, question, policy_version_id=policy_version_id, source_status="CONFIGURED", limit=5)
    answer = grounded_answer(question, results)
    answer["policy_version_id"] = str(policy_version_id) if policy_version_id else None
    return answer
