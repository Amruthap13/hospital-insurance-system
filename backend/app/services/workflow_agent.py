"""Backend-only LangGraph insurance workflow coordinator.

Graph::

    load_application -> coordinate_processing -> detect_missing_information -> notify_patient
        -> route ─┬─ await_processing     (automated document processing still running)
                  ├─ await_human_review   (human-review interruption: a staff decision is required)
                  ├─ await_insurer        (the simulated insurer's manual review is pending)
                  ├─ await_patient        (mandatory documents/information or insurer requests missing)
                  └─ run_eligibility      (invoke the deterministic eligibility service)
                       -> prepare_insurer_submission (read-only readiness report for staff)
        -> finish -> END

The graph prepares and routes work. It never verifies or rejects documents, submits to
the insurer, approves or rejects applications (the simulated insurer service is the only
authority for that decision), changes clinical, treatment, or discharge records, or runs
arbitrary SQL. Those limits are enforced by ``agent_write_guard``: the only entity types
it may write are listed in ``WORKFLOW_ALLOWED_WRITES``. Each node commits atomically and
retries transient database failures a bounded number of times.

A run that stops at ``await_human_review`` is persisted with status ``WAITING_HUMAN``.
After staff record their decisions, an administrator resumes it; the resumed run
re-reads current state from the database rather than trusting stale graph state.
"""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    AgentAction, ApplicationStatus, AuditLog, DocumentProcessingJob, DocumentProcessingStatus, DocumentStatus,
    EligibilityCheck, InsuranceApplication, Notification, User,
)
from app.services.agent_runtime import agent_write_guard, bounded_node, record_action
from app.services.application_state import AWAITING_HUMAN_STATUSES, IN_PROCESSING_STATUSES, document_status, missing_requirements
from app.services.eligibility import evaluate_application_eligibility
from app.services.simulated_insurer import InsurerDecisionType, latest_decision, outstanding_requests, submission_blockers

WORKFLOW_ALLOWED_WRITES: tuple[type, ...] = (AgentAction, Notification, DocumentProcessingJob, EligibilityCheck, AuditLog)
TERMINAL_APPLICATION_STATUSES = frozenset({ApplicationStatus.APPROVED, ApplicationStatus.REJECTED})
ROUTE_STATUS = {"await_processing": "WAITING_PROCESSING", "await_human_review": "WAITING_HUMAN", "await_insurer": "WAITING_HUMAN", "await_patient": "WAITING_PATIENT", "run_eligibility": "COMPLETED", "closed": "COMPLETED"}
ROUTES = ("await_processing", "await_human_review", "await_insurer", "await_patient", "run_eligibility", "closed")
WAITING_STATUSES = frozenset({"WAITING_PROCESSING", "WAITING_HUMAN", "WAITING_PATIENT"})
WORKFLOW_RECURSION_LIMIT = 12
NOTIFICATION_TYPE = "AGENT_WORKFLOW"
NOTIFICATION_TITLE = "Insurance documents require attention"


class WorkflowState(TypedDict, total=False):
    db: Session
    run_id: UUID
    application_id: UUID
    actor: User
    application: InsuranceApplication
    application_closed: bool
    insurer_manual_review: bool
    insurer_requests: list[dict[str, Any]]
    insurer_submission: dict[str, Any] | None
    processing_pending: list[UUID]
    processing_jobs_enqueued: list[UUID]
    review_documents: list[UUID]
    missing_documents: list[str]
    missing_information: list[str]
    notifications_created: int
    route: str
    eligibility: dict[str, Any] | None
    eligibility_preparation: dict[str, Any]
    limitations: list[str]


def load_application(state: WorkflowState) -> WorkflowState:
    application = state["db"].get(InsuranceApplication, state["application_id"])
    if application is None:
        raise LookupError("Insurance application not found")
    if application.patient is None:
        raise LookupError("Insurance application has no patient")
    closed = ApplicationStatus(application.status) in TERMINAL_APPLICATION_STATUSES
    decision = latest_decision(state["db"], application.id)
    manual_review = decision is not None and InsurerDecisionType(decision.decision) == InsurerDecisionType.MANUAL_REVIEW
    requests = [item for item in outstanding_requests(application, decision) if not item["resolved"]]
    record_action(state["db"], state["run_id"], node_name="load_application", tool_name="get_application", status="COMPLETED",
                  output_metadata={"patient_scoped": True, "application_status": ApplicationStatus(application.status).value, "closed": closed,
                                   "insurer_decision": decision.decision if decision else None})
    return {**state, "application": application, "application_closed": closed, "insurer_manual_review": manual_review, "insurer_requests": requests}


def coordinate_processing(state: WorkflowState) -> WorkflowState:
    """Make sure every uploaded document is queued for the durable processing worker."""
    db, application = state["db"], state["application"]
    pending: list[UUID] = []
    enqueued: list[UUID] = []
    review: list[UUID] = []
    for document in application.documents:
        status = document_status(document)
        if status in IN_PROCESSING_STATUSES:
            pending.append(document.id)
            job = document.processing_job
            if job is None:
                db.add(DocumentProcessingJob(document_id=document.id))
                enqueued.append(document.id)
            elif DocumentProcessingStatus(job.status) == DocumentProcessingStatus.FAILED:
                # The worker exhausted its bounded retries; a human must decide.
                pending.remove(document.id)
                review.append(document.id)
        elif status in AWAITING_HUMAN_STATUSES:
            review.append(document.id)
    record_action(db, state["run_id"], node_name="coordinate_processing", tool_name="document_processing_queue", status="COMPLETED",
                  output_metadata={"pending_count": len(pending), "enqueued_count": len(enqueued), "review_count": len(review)})
    return {**state, "processing_pending": pending, "processing_jobs_enqueued": enqueued, "review_documents": review}


def detect_missing_information(state: WorkflowState) -> WorkflowState:
    application = state["application"]
    missing_docs = [req.document_type for req in missing_requirements(application.policy_version.document_requirements, application.documents)]
    for request in state.get("insurer_requests", []):  # unresolved additional-information requests from the insurer
        if request["document_type"] not in missing_docs:
            missing_docs.append(request["document_type"])
    missing_info: list[str] = []
    if application.requested_amount is None:
        missing_info.append("requested_amount")
    required_fields = (application.package.applicable_conditions or {}).get("required_fields", [])
    values = {"admission_id": application.admission_id, "requested_amount": application.requested_amount}
    for field in required_fields if isinstance(required_fields, list) else []:
        if str(field) in values and not values[str(field)] and str(field) not in missing_info:
            missing_info.append(str(field))
    record_action(state["db"], state["run_id"], node_name="detect_missing_information", tool_name="missing_requirements", status="COMPLETED",
                  output_metadata={"missing_document_count": len(missing_docs), "missing_information": missing_info})
    return {**state, "missing_documents": missing_docs, "missing_information": missing_info}


def notify_patient(state: WorkflowState) -> WorkflowState:
    """Tell the patient what to upload, without duplicating an unread identical notice."""
    db, application = state["db"], state["application"]
    missing = state.get("missing_documents", [])
    count = 0
    if missing and not state.get("application_closed"):
        body = "Your insurance application is missing required documents: " + ", ".join(missing) + ". Please upload them on the Documents page."
        duplicate = db.scalar(select(Notification.id).where(Notification.user_id == application.patient.user_id, Notification.notification_type == NOTIFICATION_TYPE,
                                                            Notification.title == NOTIFICATION_TITLE, Notification.body == body, Notification.read_at.is_(None)).limit(1))
        if duplicate is None:
            db.add(Notification(user_id=application.patient.user_id, patient_id=application.patient_id, notification_type=NOTIFICATION_TYPE, title=NOTIFICATION_TITLE, body=body))
            count = 1
    record_action(db, state["run_id"], node_name="notify_patient", tool_name="create_patient_notification", status="COMPLETED", output_metadata={"notifications_created": count, "deduplicated": bool(missing) and count == 0})
    return {**state, "notifications_created": count}


def route(state: WorkflowState) -> str:
    if state.get("application_closed"):
        return "closed"
    if state.get("insurer_manual_review"):
        return "await_insurer"
    if state.get("processing_pending"):
        return "await_processing"
    if state.get("review_documents"):
        return "await_human_review"
    if state.get("missing_documents") or state.get("missing_information"):
        return "await_patient"
    return "run_eligibility"


def _preparation(state: WorkflowState, ready: bool) -> dict[str, Any]:
    return {"ready_for_authorized_check": ready, "required_documents_missing": state.get("missing_documents", []), "missing_information": state.get("missing_information", []),
            "documents_awaiting_processing": [str(item) for item in state.get("processing_pending", [])], "documents_awaiting_human_review": [str(item) for item in state.get("review_documents", [])],
            "deterministic_service_required": True, "insurer_decision_required": True}


def _waiting_node(route_name: str, reason: str):
    def node(state: WorkflowState) -> WorkflowState:
        record_action(state["db"], state["run_id"], node_name=route_name, tool_name=None, status=ROUTE_STATUS[route_name], output_metadata={"reason": reason})
        return {**state, "route": route_name, "eligibility": None, "eligibility_preparation": _preparation(state, False)}
    return node


def closed(state: WorkflowState) -> WorkflowState:
    record_action(state["db"], state["run_id"], node_name="closed", tool_name=None, status="COMPLETED", output_metadata={"reason": "application already has a recorded insurer decision"})
    return {**state, "route": "closed", "eligibility": None, "eligibility_preparation": _preparation(state, False)}


def run_eligibility(state: WorkflowState) -> WorkflowState:
    """Invoke the deterministic eligibility service. The agent does not decide eligibility."""
    db, application, actor = state["db"], state["application"], state["actor"]
    result = evaluate_application_eligibility(db, application, actor_user_id=actor.id, trigger={"source": "INSURANCE_WORKFLOW_AGENT", "run_id": str(state["run_id"])})
    eligibility = {"id": str(result.id), "status": result.status.value if hasattr(result.status, "value") else str(result.status), "reasons": list(result.details.get("reasons", []))}
    record_action(db, state["run_id"], node_name="run_eligibility", tool_name="deterministic_eligibility_service", status="COMPLETED", output_metadata={"eligibility_check_id": eligibility["id"], "eligibility_status": eligibility["status"]})
    return {**state, "route": "run_eligibility", "eligibility": eligibility, "eligibility_preparation": _preparation(state, True)}


def prepare_insurer_submission(state: WorkflowState) -> WorkflowState:
    """Report whether staff can submit to the simulated insurer. Read-only: the agent never submits or decides."""
    db, application = state["db"], state["application"]
    blockers = submission_blockers(db, application)
    report = {"ready": not blockers, "blockers": blockers,
              "authority": "Submission is performed by authorized staff; the decision is made only by the simulated insurer service."}
    record_action(db, state["run_id"], node_name="prepare_insurer_submission", tool_name="insurer_submission_readiness", status="COMPLETED",
                  output_metadata={"ready": report["ready"], "blocker_codes": [item["code"] for item in blockers]})
    return {**state, "insurer_submission": report}


def finish(state: WorkflowState) -> WorkflowState:
    limitations = ["The workflow agent does not verify documents or approve or reject applications.",
                   "Eligibility is computed only by the deterministic backend service; insurer decisions are made only by the simulated insurer service."]
    route_name = state.get("route", "")
    if route_name == "await_human_review":
        limitations.append("Human review is required before the workflow can continue. Resume the run after the documents have a staff decision.")
    elif route_name == "await_processing":
        limitations.append("Automated document processing is still running. Resume the run after it finishes.")
    elif route_name == "await_insurer":
        limitations.append("The simulated insurer is reviewing the submission manually. Resume the run after the insurer's decision is recorded.")
    elif route_name == "await_patient":
        limitations.append("The patient must provide missing documents or information before eligibility can be evaluated.")
    elif route_name == "closed":
        limitations.append("The application already has a recorded insurer decision; no further workflow action was taken.")
    record_action(state["db"], state["run_id"], node_name="finish", tool_name=None, status=ROUTE_STATUS.get(route_name, "COMPLETED"), output_metadata={"route": route_name})
    return {**state, "limitations": limitations}


def build_workflow_graph():
    graph = StateGraph(WorkflowState)
    nodes = {
        "load_application": load_application, "coordinate_processing": coordinate_processing, "detect_missing_information": detect_missing_information,
        "notify_patient": notify_patient, "await_processing": _waiting_node("await_processing", "documents are still being processed"),
        "await_human_review": _waiting_node("await_human_review", "documents require a human staff decision"),
        "await_insurer": _waiting_node("await_insurer", "the simulated insurer's manual review is pending"),
        "await_patient": _waiting_node("await_patient", "mandatory documents or information are missing"),
        "run_eligibility": run_eligibility, "prepare_insurer_submission": prepare_insurer_submission, "closed": closed, "finish": finish,
    }
    for name, node in nodes.items():
        graph.add_node(name, bounded_node(name, node))
    graph.add_edge(START, "load_application")
    graph.add_edge("load_application", "coordinate_processing")
    graph.add_edge("coordinate_processing", "detect_missing_information")
    graph.add_edge("detect_missing_information", "notify_patient")
    graph.add_conditional_edges("notify_patient", route, {name: name for name in ROUTES})
    graph.add_edge("run_eligibility", "prepare_insurer_submission")
    graph.add_edge("prepare_insurer_submission", "finish")
    for name in ROUTES:
        if name != "run_eligibility":
            graph.add_edge(name, "finish")
    graph.add_edge("finish", END)
    return graph.compile()


WORKFLOW_GRAPH = build_workflow_graph()


def run_workflow_graph(db: Session, *, application_id: UUID, actor: User, run_id: UUID) -> WorkflowState:
    with agent_write_guard(db, allowed_writes=WORKFLOW_ALLOWED_WRITES, agent="Insurance workflow agent"):
        return WORKFLOW_GRAPH.invoke({"db": db, "run_id": run_id, "application_id": application_id, "actor": actor, "limitations": []}, config={"recursion_limit": WORKFLOW_RECURSION_LIMIT})


def workflow_result(state: WorkflowState) -> dict[str, Any]:
    """JSON-safe summary persisted on the AgentRun and returned by the API."""
    route_name = state.get("route", "")
    return {
        "route": route_name, "status": ROUTE_STATUS.get(route_name, "COMPLETED"),
        "missing_documents": list(state.get("missing_documents", [])), "missing_information": list(state.get("missing_information", [])),
        "documents_requiring_review": [str(item) for item in state.get("review_documents", [])],
        "documents_processing": [str(item) for item in state.get("processing_pending", [])],
        "processing_jobs_enqueued": [str(item) for item in state.get("processing_jobs_enqueued", [])],
        "eligibility": state.get("eligibility"), "eligibility_preparation": state.get("eligibility_preparation", {}),
        "notifications_created": state.get("notifications_created", 0), "limitations": list(state.get("limitations", [])),
        "insurer_requests": list(state.get("insurer_requests", [])), "insurer_submission": state.get("insurer_submission"),
    }
