"""Bounded LangGraph agent APIs with backend-enforced authorization.

Authorization is decided here and in ``agent_runtime.agent_write_guard`` (backend code),
never by the language model:

* the patient assistant is PATIENT-only and only ever sees the authenticated patient's data;
* the insurance workflow agent, its history, and resumption are ADMIN-only;
* both graphs run under a write guard that rejects any write outside their grant.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import require_roles
from app.db.models import AgentConversation, AgentConversationMessage, AgentRun, InsuranceApplication, Patient, User, UserRole
from app.db.session import get_db
from app.schemas import (
    AgentConversationResponse, AgentConversationSummaryResponse, AgentMessageResponse, AgentRunResponse,
    PatientAgentChatRequest, PatientAgentChatResponse, WorkflowRunResponse,
)
from app.services.agent_runtime import AgentAuthorityError, fail_run, finish_run
from app.services.agent_tools import owns_application
from app.services.patient_agent import run_patient_graph
from app.services.workflow_agent import WAITING_STATUSES, run_workflow_graph, workflow_result

router = APIRouter(prefix="/agents", tags=["LangGraph agents"])

PATIENT_AGENT = "PATIENT_ASSISTANCE"
WORKFLOW_AGENT = "INSURANCE_WORKFLOW"
RUNNING_RUN_STALE_AFTER = timedelta(minutes=10)


def _patient_for(db: Session, user: User) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is None:
        raise HTTPException(404, "Patient profile not found")
    return patient


def _conversation(db: Session, conversation_id: UUID | None, user: User) -> AgentConversation:
    if conversation_id is not None:
        conversation = db.scalar(select(AgentConversation).where(AgentConversation.id == conversation_id, AgentConversation.user_id == user.id, AgentConversation.agent_type == PATIENT_AGENT))
        if conversation is None:
            raise HTTPException(404, "Conversation not found")
        return conversation
    conversation = AgentConversation(user_id=user.id, agent_type=PATIENT_AGENT)
    db.add(conversation)
    db.flush()
    return conversation


@router.post("/patient/chat", response_model=PatientAgentChatResponse)
def patient_chat(payload: PatientAgentChatRequest, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> PatientAgentChatResponse:
    patient = _patient_for(db, user)
    if payload.application_id is not None and not owns_application(db, user, payload.application_id):
        raise HTTPException(404, "Application not found")
    conversation = _conversation(db, payload.conversation_id, user)
    run = AgentRun(agent_type=PATIENT_AGENT, user_id=user.id, patient_id=patient.id, application_id=payload.application_id, conversation_id=conversation.id,
                   status="RUNNING", input_summary=f"message_length={len(payload.message)}")
    db.add(run)
    db.add(AgentConversationMessage(conversation_id=conversation.id, role="user", content=payload.message, sources=[]))
    conversation.updated_at = datetime.now(timezone.utc)
    db.commit()
    try:
        result = run_patient_graph(db, user=user, run_id=run.id, question=payload.message, application_id=payload.application_id)
    except AgentAuthorityError as exc:
        fail_run(db, run, exc)
        raise HTTPException(403, "The requested action is outside the assistant's authority and was rejected") from exc
    except Exception as exc:
        fail_run(db, run, exc)
        raise HTTPException(503, "Patient assistance agent is temporarily unavailable") from exc
    answer = str(result.get("answer") or "I could not produce a response.")
    sources = list(result.get("sources", []))
    limitations = list(result.get("limitations", []))
    intent = result.get("intent")
    db.add(AgentConversationMessage(conversation_id=conversation.id, role="assistant", content=answer, sources=sources))
    conversation.updated_at = datetime.now(timezone.utc)
    finish_run(db, run, status="COMPLETED", output_summary=f"intent={intent};source_count={len(sources)}", result={"intent": intent, "source_count": len(sources), "limitations": limitations})
    return PatientAgentChatResponse(conversation_id=conversation.id, run_id=run.id, intent=intent, answer=answer, sources=sources, limitations=limitations)


@router.get("/patient/conversations", response_model=list[AgentConversationSummaryResponse])
def patient_conversations(db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> list[AgentConversationSummaryResponse]:
    conversations = db.scalars(select(AgentConversation).where(AgentConversation.user_id == user.id, AgentConversation.agent_type == PATIENT_AGENT).order_by(AgentConversation.updated_at.desc())).all()
    summaries = []
    for conversation in conversations:
        messages = conversation.messages
        preview = next((item.content for item in reversed(messages) if item.role == "user"), None)
        summaries.append(AgentConversationSummaryResponse(conversation_id=conversation.id, created_at=conversation.created_at, updated_at=conversation.updated_at,
                                                          message_count=len(messages), last_message_preview=preview[:120] if preview else None))
    return summaries


@router.get("/patient/conversations/{conversation_id}", response_model=AgentConversationResponse)
def patient_conversation(conversation_id: UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.PATIENT))) -> AgentConversationResponse:
    conversation = db.scalar(select(AgentConversation).where(AgentConversation.id == conversation_id, AgentConversation.user_id == user.id, AgentConversation.agent_type == PATIENT_AGENT))
    if conversation is None:
        raise HTTPException(404, "Conversation not found")
    return AgentConversationResponse(conversation_id=conversation.id, agent_type=conversation.agent_type, messages=[AgentMessageResponse.model_validate(item) for item in conversation.messages])


def _start_workflow(db: Session, application_id: UUID, admin: User, *, parent: AgentRun | None = None) -> WorkflowRunResponse:
    if db.get(InsuranceApplication, application_id) is None:
        raise HTTPException(404, "Insurance application not found")
    cutoff = datetime.now(timezone.utc) - RUNNING_RUN_STALE_AFTER
    active = db.scalar(select(func.count(AgentRun.id)).where(AgentRun.agent_type == WORKFLOW_AGENT, AgentRun.application_id == application_id, AgentRun.status == "RUNNING", AgentRun.started_at >= cutoff))
    if active:
        raise HTTPException(409, "A workflow run is already in progress for this application")
    run = AgentRun(agent_type=WORKFLOW_AGENT, user_id=admin.id, application_id=application_id, parent_run_id=parent.id if parent else None, status="RUNNING",
                   input_summary=f"application_id={application_id}" + (f";resumed_from={parent.id}" if parent else ""))
    db.add(run)
    if parent is not None:
        parent.status = "RESUMED"
    db.commit()
    try:
        state = run_workflow_graph(db, application_id=application_id, actor=admin, run_id=run.id)
    except AgentAuthorityError as exc:
        fail_run(db, run, exc)
        raise HTTPException(403, "A workflow operation was outside the agent's authority and was rejected") from exc
    except LookupError as exc:
        fail_run(db, run, exc)
        raise HTTPException(404, "Insurance application not found") from exc
    except Exception as exc:
        fail_run(db, run, exc)
        raise HTTPException(503, "Insurance workflow agent is temporarily unavailable") from exc
    result = workflow_result(state)
    finish_run(db, run, status=result["status"], output_summary=f"route={result['route']};missing={len(result['missing_documents'])};review={len(result['documents_requiring_review'])}", result=result)
    return WorkflowRunResponse(run_id=run.id, application_id=application_id, parent_run_id=run.parent_run_id, **result)


@router.post("/workflow/applications/{application_id}", response_model=WorkflowRunResponse)
def workflow(application_id: UUID, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> WorkflowRunResponse:
    return _start_workflow(db, application_id, admin)


@router.post("/workflow/runs/{run_id}/resume", response_model=WorkflowRunResponse)
def resume_workflow(run_id: UUID, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> WorkflowRunResponse:
    """Resume an interrupted run. State is re-read from the database, never from the stale run."""
    parent = db.get(AgentRun, run_id)
    if parent is None or parent.agent_type != WORKFLOW_AGENT:
        raise HTTPException(404, "Workflow run not found")
    if parent.status not in WAITING_STATUSES or parent.application_id is None:
        raise HTTPException(409, "Only a waiting workflow run can be resumed")
    return _start_workflow(db, parent.application_id, admin, parent=parent)


@router.get("/workflow/applications/{application_id}/runs", response_model=list[AgentRunResponse])
def workflow_history(application_id: UUID, db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> list[AgentRun]:
    if db.get(InsuranceApplication, application_id) is None:
        raise HTTPException(404, "Insurance application not found")
    return list(db.scalars(select(AgentRun).where(AgentRun.agent_type == WORKFLOW_AGENT, AgentRun.application_id == application_id).order_by(AgentRun.started_at.desc())).all())


@router.get("/runs/{run_id}", response_model=AgentRunResponse)
def agent_run(run_id: UUID, db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> AgentRun:
    run = db.get(AgentRun, run_id)
    if run is None:
        raise HTTPException(404, "Agent run not found")
    return run
