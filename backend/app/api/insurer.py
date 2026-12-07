"""Phase 8 simulated insurer APIs.

Only administrators (acting as hospital insurance coordinators) may configure the simulated
insurer, submit applications, or record the simulated insurer's manual-review decision.
Patients may read the insurer state of their own applications only. Decisions themselves
are produced by the deterministic engine in ``app.services.simulated_insurer``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.auth import require_roles
from app.db.models import InsuranceApplication, InsuranceProvider, InsurerDecisionType, InsurerSubmission, Notification, SimulatedInsurer, User, UserRole
from app.db.session import get_db
from app.schemas import InsurerManualDecisionRequest, NotificationResponse, SimulatedInsurerCreateRequest, SimulatedInsurerResponse, SimulatedInsurerUpdateRequest
from app.services.simulated_insurer import (
    InsurerRules, ManualDecisionRefused, SubmissionRefused, insurer_summary, latest_decision, outstanding_requests,
    NOTIFICATION_TYPE, record_manual_decision, submission_blockers, submission_view, submissions_for, submit_application,
)

router = APIRouter(prefix="/insurer", tags=["simulated insurer"])


def _rules(raw: dict) -> dict:
    try:
        return InsurerRules.model_validate(raw).model_dump(mode="json")
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=[{"loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]) from None


def _application(db: Session, application_id: UUID, user: User, request: Request) -> InsuranceApplication:
    application = db.get(InsuranceApplication, application_id)
    if application is None:
        raise HTTPException(status_code=404, detail="Insurance application not found")
    if user.role == UserRole.PATIENT and (user.patient is None or application.patient_id != user.patient.id):
        record_audit(db, action="insurer_access_denied", entity_type="InsuranceApplication", entity_id=application.id, actor_user_id=user.id,
                     ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=403, detail="Patients may only view their own applications")
    return application


def _state(db: Session, application: InsuranceApplication, *, internal: bool) -> dict:
    view = {"application_id": str(application.id), "application_status": application.status.value if hasattr(application.status, "value") else application.status,
            "summary": insurer_summary(db, application),
            "submissions": [submission_view(item, internal=internal) for item in submissions_for(db, application.id)]}
    if internal:
        blockers = submission_blockers(db, application)
        view["readiness"] = {"ready": not blockers, "blockers": blockers}
    return view


@router.get("/insurers", response_model=list[SimulatedInsurerResponse])
def list_insurers(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[SimulatedInsurer]:
    return list(db.scalars(select(SimulatedInsurer).order_by(SimulatedInsurer.name)).all())


@router.post("/insurers", response_model=SimulatedInsurerResponse, status_code=status.HTTP_201_CREATED)
def create_insurer(payload: SimulatedInsurerCreateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> SimulatedInsurer:
    if db.get(InsuranceProvider, payload.provider_id) is None:
        raise HTTPException(status_code=404, detail="Insurance provider not found")
    insurer = SimulatedInsurer(provider_id=payload.provider_id, code=payload.code, name=payload.name, rules=_rules(payload.rules), is_active=payload.is_active, rules_version=1)
    db.add(insurer)
    try:
        db.flush()
        record_audit(db, action="simulated_insurer_created", entity_type="SimulatedInsurer", entity_id=insurer.id, actor_user_id=admin.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A simulated insurer already exists for this provider or code") from None
    db.refresh(insurer)
    return insurer


@router.patch("/insurers/{insurer_id}", response_model=SimulatedInsurerResponse)
def update_insurer(insurer_id: UUID, payload: SimulatedInsurerUpdateRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> SimulatedInsurer:
    insurer = db.get(SimulatedInsurer, insurer_id)
    if insurer is None:
        raise HTTPException(status_code=404, detail="Simulated insurer not found")
    changes = payload.model_dump(exclude_unset=True)
    if "rules" in changes and changes["rules"] is not None:
        insurer.rules = _rules(changes["rules"])
        insurer.rules_version += 1
    if changes.get("name"):
        insurer.name = changes["name"]
    if changes.get("is_active") is not None:
        insurer.is_active = changes["is_active"]
    record_audit(db, action="simulated_insurer_updated", entity_type="SimulatedInsurer", entity_id=insurer.id, actor_user_id=admin.id,
                 details={"fields": sorted(changes), "rules_version": insurer.rules_version})
    db.commit(); db.refresh(insurer)
    return insurer


@router.get("/applications/{application_id}")
def application_insurer_state(application_id: UUID, request: Request, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.PATIENT))) -> dict:
    application = _application(db, application_id, user, request)
    return _state(db, application, internal=user.role == UserRole.ADMIN)


@router.post("/applications/{application_id}/submissions", status_code=status.HTTP_201_CREATED)
def submit_to_insurer(application_id: UUID, request: Request, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict:
    try:
        submission, decision = submit_application(db, application_id, actor=admin)
        db.commit()
    except LookupError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Insurance application not found") from None
    except SubmissionRefused as exc:
        if exc.persist:
            db.commit()  # keep the failed eligibility re-check as an audit record
        else:
            db.rollback()
        record_audit(db, action="insurer_submission_refused", entity_type="InsuranceApplication", entity_id=application_id, actor_user_id=admin.id,
                     details={"codes": [item["code"] for item in exc.blockers]}, ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=409, detail={"message": "Application cannot be submitted to the insurer", "blockers": exc.blockers}) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={"message": "A concurrent submission for this application was already recorded", "blockers": [{"code": "DUPLICATE_SUBMISSION", "message": "Duplicate submission"}]}) from None
    application = db.get(InsuranceApplication, application_id)
    return {"submission_id": str(submission.id), "decision_id": str(decision.id), **_state(db, application, internal=True)}


@router.post("/submissions/{submission_id}/manual-decision")
def manual_decision(submission_id: UUID, payload: InsurerManualDecisionRequest, db: Session = Depends(get_db), reviewer: User = Depends(require_roles(UserRole.ADMIN))) -> dict:
    try:
        decision = record_manual_decision(db, submission_id, reviewer=reviewer, decision=InsurerDecisionType(payload.decision), reason=payload.reason,
                                          approved_amount=payload.approved_amount, conditions=payload.conditions,
                                          missing_requirements=[item.model_dump() for item in payload.missing_requirements])
        db.commit()
    except LookupError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Insurer submission not found") from None
    except ManualDecisionRefused as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    submission = db.get(InsurerSubmission, submission_id)
    application = db.get(InsuranceApplication, submission.application_id)
    return {"decision_id": str(decision.id), **_state(db, application, internal=True)}


@router.get("/notifications", response_model=list[NotificationResponse])
def my_insurer_notifications(db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> list[Notification]:
    """The calling administrator's own insurer notifications (information requests, manual reviews)."""
    return list(db.scalars(select(Notification).where(Notification.user_id == admin.id, Notification.notification_type == NOTIFICATION_TYPE)
                           .order_by(Notification.created_at.desc()).limit(50)).all())
