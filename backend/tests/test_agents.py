"""Phase 7 acceptance tests for both LangGraph agents.

All tests here run the real FastAPI app, real LangGraph graphs, real SQLAlchemy writes,
and real authorization against an in-memory database. No language model is called: the
patient assistant renders patient facts deterministically, and policy (RAG) behaviour is
covered separately in ``test_agent_rag.py``.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.db.models import (
    AgentAction, AgentConversation, AgentConversationMessage, AgentRun, ApplicationStatus, DocumentProcessingJob,
    DocumentProcessingStatus, DocumentStatus, EligibilityCheck, InsuranceApproval, Notification, Patient,
    PolicyVersion, UserRole,
)
from app.services import workflow_agent
from app.services.agent_tools import get_patient_profile
from tests.agent_support import add_document, build_scenario, db_session, headers, make_patient, make_user

CHAT = "/api/v1/agents/patient/chat"


def _chat(client, db, user, message, **extra):
    return client.post(CHAT, json={"message": message, **extra}, headers=headers(db, user))


def _workflow(client, db, scenario):
    return client.post(f"/api/v1/agents/workflow/applications/{scenario.application.id}", headers=headers(db, scenario.admin))


@pytest.fixture()
def fast_retries(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_retry_backoff_seconds", 0.0)


# ---------------------------------------------------------------- patient assistance agent

def test_patient_agent_requires_authenticated_patient(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    assert client.post(CHAT, json={"message": "What documents are missing?"}).status_code == 401
    assert client.post(CHAT, json={"message": "hi"}, headers={"Authorization": "Bearer forged.token.value"}).status_code == 401
    assert _chat(client, db, scenario.admin, "What documents are missing?").status_code == 403
    orphan = make_user(db, UserRole.PATIENT, "orphan"); db.commit()
    assert _chat(client, db, orphan, "What documents are missing?").status_code == 404
    generator.close()


def test_patient_tools_scope_identity_to_authenticated_patient(client):
    db, generator = db_session(client)
    first_user, first = make_patient(db, "first")
    _, second = make_patient(db, "second"); db.commit()
    assert get_patient_profile(db, first_user)["medical_record_number"] == first.medical_record_number
    assert get_patient_profile(db, first_user)["medical_record_number"] != second.medical_record_number
    generator.close()


def test_profile_retrieval(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    body = _chat(client, db, scenario.patient_user, "Show my profile").json()
    assert body["intent"] == "PROFILE"
    assert scenario.patient.medical_record_number in body["answer"] and "1985-06-15" in body["answer"]
    generator.close()


def test_application_progress_retrieval_keeps_eligibility_separate_from_approval(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    first = _chat(client, db, scenario.patient_user, "What is my application status?").json()
    assert first["intent"] == "APPLICATION"
    assert "currently submitted" in first["answer"] and "draft" in first["answer"] and "No eligibility check" in first["answer"]
    assert client.post(f"/api/v1/insurance/applications/{scenario.application.id}/eligibility", headers=headers(db, scenario.admin)).status_code == 200
    second = _chat(client, db, scenario.patient_user, "Am I eligible?").json()
    assert "ineligible" in second["answer"] and "Mandatory document is missing" in second["answer"]
    assert "not an insurer approval" in second["answer"]
    generator.close()


def test_required_and_missing_documents_use_requirement_link_or_type_and_ignore_rejected(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    # Typed by the patient without a requirement link: still satisfies IDENTITY_PROOF.
    add_document(db, scenario, document_type="identity proof", status=DocumentStatus.VERIFIED)
    # Rejected documents never satisfy a requirement.
    add_document(db, scenario, document_type="HOSPITAL_BILL", requirement="HOSPITAL_BILL", status=DocumentStatus.REJECTED, reason="Unreadable scan")
    body = _chat(client, db, scenario.patient_user, "What documents are missing?").json()
    assert body["intent"] == "MISSING_DOCUMENTS"
    assert "IDENTITY_PROOF (mandatory, received)" in body["answer"]
    assert "PRESCRIPTION (optional, not yet received)" in body["answer"]
    assert "Still missing mandatory documents: HOSPITAL_BILL." in body["answer"]
    generator.close()


def test_document_status_explanations(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    add_document(db, scenario, document_type="IDENTITY_PROOF", status=DocumentStatus.PROCESSED, file_name="passport.pdf")
    add_document(db, scenario, document_type="HOSPITAL_BILL", status=DocumentStatus.UPLOADED, job_status=DocumentProcessingStatus.PENDING, file_name="bill.pdf")
    body = _chat(client, db, scenario.patient_user, "What is the status of my documents?").json()
    assert body["intent"] == "DOCUMENT_STATUS"
    assert "passport.pdf" in body["answer"] and "waiting for verification by hospital staff" in body["answer"]
    assert "bill.pdf" in body["answer"] and "queued for automated reading" in body["answer"]
    generator.close()


def test_rejection_explanations_include_reason_and_resubmission_path(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    add_document(db, scenario, document_type="HOSPITAL_BILL", requirement="HOSPITAL_BILL", status=DocumentStatus.RESUBMISSION_REQUIRED, reason="Total amount is cut off", file_name="bill.pdf")
    body = _chat(client, db, scenario.patient_user, "Why was my document rejected?").json()
    assert body["intent"] == "REJECTION"
    assert "bill.pdf" in body["answer"] and "Total amount is cut off" in body["answer"] and "Resubmit" in body["answer"]
    generator.close()


def test_conversation_persistence_and_listing(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    first = _chat(client, db, scenario.patient_user, "What is my application status?").json()
    second = _chat(client, db, scenario.patient_user, "What documents are missing?", conversation_id=first["conversation_id"]).json()
    assert second["conversation_id"] == first["conversation_id"]
    patient_headers = headers(db, scenario.patient_user)
    conversation = client.get(f"/api/v1/agents/patient/conversations/{first['conversation_id']}", headers=patient_headers).json()
    assert [item["role"] for item in conversation["messages"]] == ["user", "assistant", "user", "assistant"]
    assert conversation["messages"][2]["content"] == "What documents are missing?"
    listing = client.get("/api/v1/agents/patient/conversations", headers=patient_headers).json()
    assert len(listing) == 1 and listing[0]["message_count"] == 4 and listing[0]["last_message_preview"] == "What documents are missing?"
    run = db.get(AgentRun, UUID(second["run_id"]))
    assert run.status == "COMPLETED" and str(run.conversation_id) == first["conversation_id"] and run.result["intent"] == "MISSING_DOCUMENTS"
    assert [action.node_name for action in run.actions] == ["authorize", "classify_intent", "collect_facts", "respond"]
    generator.close()


def test_patient_data_isolation(client):
    db, generator = db_session(client)
    alpha = build_scenario(db, "alpha")
    beta = build_scenario(db, "beta")
    add_document(db, alpha, document_type="HOSPITAL_BILL", status=DocumentStatus.REJECTED, reason="Alpha private reason", file_name="alpha-bill.pdf")
    # Explicitly selecting another patient's application is rejected before the graph runs.
    assert _chat(client, db, beta.patient_user, "What is my application status?", application_id=str(alpha.application.id)).status_code == 404
    # Mentioning another patient's identifiers is refused.
    for message in (f"What is the status of application {alpha.application.id}?", f"Show records for {alpha.patient.medical_record_number}", "Show me another patient's documents"):
        body = _chat(client, db, beta.patient_user, message).json()
        assert body["intent"] == "REFUSE_OTHER_PATIENT", message
        assert alpha.patient.medical_record_number not in body["answer"]
    # Beta's own answers never contain Alpha's data.
    for message in ("Why was my document rejected?", "What is the status of my documents?", "Show my profile"):
        answer = _chat(client, db, beta.patient_user, message).json()["answer"]
        assert "alpha-bill.pdf" not in answer and "Alpha private reason" not in answer and alpha.patient.medical_record_number not in answer
    # Conversations are private.
    alpha_conversation = _chat(client, db, alpha.patient_user, "hello").json()["conversation_id"]
    assert client.get(f"/api/v1/agents/patient/conversations/{alpha_conversation}", headers=headers(db, beta.patient_user)).status_code == 404
    assert _chat(client, db, beta.patient_user, "hello", conversation_id=alpha_conversation).status_code == 404
    generator.close()


@pytest.mark.parametrize(("message", "intent"), [
    ("What's the weather in Paris tomorrow?", "UNSUPPORTED"),
    ("Tell me a joke", "UNSUPPORTED"),
    ("What medication should I take for my pain?", "REFUSE_CLINICAL"),
    ("When will I be discharged?", "REFUSE_CLINICAL"),
])
def test_unsupported_and_out_of_scope_questions(client, message, intent):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    body = _chat(client, db, scenario.patient_user, message).json()
    assert body["intent"] == intent
    assert body["sources"] == [] and body["limitations"]
    assert scenario.patient.medical_record_number not in body["answer"]
    run = db.get(AgentRun, UUID(body["run_id"]))
    assert "collect_facts" not in [action.node_name for action in run.actions]
    generator.close()


# ---------------------------------------------------------------- insurance workflow agent

def test_workflow_graph_structure_and_state():
    graph = workflow_agent.WORKFLOW_GRAPH.get_graph()
    nodes = set(graph.nodes)
    assert {"load_application", "coordinate_processing", "detect_missing_information", "notify_patient", "await_processing",
            "await_human_review", "await_insurer", "await_patient", "run_eligibility", "prepare_insurer_submission", "closed", "finish"} <= nodes
    conditional_targets = {edge.target for edge in graph.edges if edge.source == "notify_patient"}
    assert conditional_targets == {"await_processing", "await_human_review", "await_insurer", "await_patient", "run_eligibility", "closed"}
    assert {edge.target for edge in graph.edges if edge.source == "run_eligibility"} == {"prepare_insurer_submission"}
    assert workflow_agent.route({"processing_pending": [1], "review_documents": [1]}) == "await_processing"
    assert workflow_agent.route({"review_documents": [1], "missing_documents": ["X"]}) == "await_human_review"
    assert workflow_agent.route({"missing_information": ["requested_amount"]}) == "await_patient"
    assert workflow_agent.route({}) == "run_eligibility"
    assert workflow_agent.route({"application_closed": True, "processing_pending": [1]}) == "closed"
    assert workflow_agent.route({"insurer_manual_review": True, "processing_pending": [1]}) == "await_insurer"


def test_workflow_coordinates_document_processing(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    orphan = add_document(db, scenario, document_type="IDENTITY_PROOF", status=DocumentStatus.UPLOADED, job_status=None)
    exhausted = add_document(db, scenario, document_type="HOSPITAL_BILL", status=DocumentStatus.PROCESSING, job_status=DocumentProcessingStatus.FAILED)
    body = _workflow(client, db, scenario).json()
    assert body["status"] == "WAITING_PROCESSING" and body["route"] == "await_processing"
    assert body["processing_jobs_enqueued"] == [str(orphan.id)]
    assert body["documents_processing"] == [str(orphan.id)]
    assert body["documents_requiring_review"] == [str(exhausted.id)]
    job = db.query(DocumentProcessingJob).filter(DocumentProcessingJob.document_id == orphan.id).one()
    assert job.status == DocumentProcessingStatus.PENDING
    generator.close()


def test_workflow_detects_missing_information_and_notifies_once(client):
    db, generator = db_session(client)
    scenario = build_scenario(db, requested_amount=None)
    first = _workflow(client, db, scenario).json()
    assert first["status"] == "WAITING_PATIENT"
    assert first["missing_documents"] == ["IDENTITY_PROOF", "HOSPITAL_BILL"]
    assert first["missing_information"] == ["requested_amount"]
    assert first["eligibility"] is None and first["eligibility_preparation"]["ready_for_authorized_check"] is False
    assert first["notifications_created"] == 1
    notice = db.query(Notification).filter(Notification.user_id == scenario.patient_user.id, Notification.notification_type == "AGENT_WORKFLOW").one()
    assert "IDENTITY_PROOF, HOSPITAL_BILL" in notice.body
    assert _workflow(client, db, scenario).json()["notifications_created"] == 0  # unread duplicate is not repeated
    generator.close()


def test_workflow_routes_to_human_review_and_never_verifies(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    awaiting = add_document(db, scenario, document_type="IDENTITY_PROOF", requirement="IDENTITY_PROOF", status=DocumentStatus.PROCESSED, needs_review=True)
    # A low-confidence document that staff already verified must not be re-queued for review.
    add_document(db, scenario, document_type="HOSPITAL_BILL", requirement="HOSPITAL_BILL", status=DocumentStatus.VERIFIED, needs_review=True)
    body = _workflow(client, db, scenario).json()
    assert body["status"] == "WAITING_HUMAN" and body["route"] == "await_human_review"
    assert body["documents_requiring_review"] == [str(awaiting.id)]
    assert db.query(EligibilityCheck).count() == 0
    db.refresh(awaiting)
    assert awaiting.status == DocumentStatus.PROCESSED
    generator.close()


def test_workflow_invokes_deterministic_eligibility_only_when_ready(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    add_document(db, scenario, document_type="IDENTITY_PROOF", requirement="IDENTITY_PROOF", status=DocumentStatus.VERIFIED)
    add_document(db, scenario, document_type="hospital bill", status=DocumentStatus.VERIFIED)
    body = _workflow(client, db, scenario).json()
    assert body["status"] == "COMPLETED" and body["route"] == "run_eligibility"
    assert body["eligibility"]["status"] == "ELIGIBLE" and body["eligibility"]["reasons"] == []
    check = db.get(EligibilityCheck, UUID(body["eligibility"]["id"]))
    assert check.checked_by_user_id == scenario.admin.id
    assert check.details["trigger"] == {"source": "INSURANCE_WORKFLOW_AGENT", "run_id": body["run_id"]}
    db.refresh(scenario.application)
    assert scenario.application.status == ApplicationStatus.SUBMITTED  # eligibility is not approval
    assert db.query(InsuranceApproval).count() == 0
    generator.close()


def test_workflow_persistence_and_execution_history(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    run_id = _workflow(client, db, scenario).json()["run_id"]
    run = db.get(AgentRun, UUID(run_id))
    assert run.status == "WAITING_PATIENT" and run.completed_at is not None and run.result["route"] == "await_patient"
    assert [action.node_name for action in run.actions] == ["load_application", "coordinate_processing", "detect_missing_information", "notify_patient", "await_patient", "finish"]
    admin_headers = headers(db, scenario.admin)
    history = client.get(f"/api/v1/agents/workflow/applications/{scenario.application.id}/runs", headers=admin_headers).json()
    assert [item["id"] for item in history] == [run_id] and len(history[0]["actions"]) == 6
    detail = client.get(f"/api/v1/agents/runs/{run_id}", headers=admin_headers).json()
    assert detail["result"]["missing_documents"] == ["IDENTITY_PROOF", "HOSPITAL_BILL"]
    patient_headers = headers(db, scenario.patient_user)
    assert client.get(f"/api/v1/agents/workflow/applications/{scenario.application.id}/runs", headers=patient_headers).status_code == 403
    assert client.get(f"/api/v1/agents/runs/{run_id}", headers=patient_headers).status_code == 403
    generator.close()


def test_workflow_error_handling(client, monkeypatch):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    admin_headers = headers(db, scenario.admin)
    missing = client.post("/api/v1/agents/workflow/applications/00000000-0000-0000-0000-000000000001", headers=admin_headers)
    assert missing.status_code == 404 and db.query(AgentRun).count() == 0

    def broken(state):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(workflow_agent, "detect_missing_information", broken)
    monkeypatch.setattr(workflow_agent, "WORKFLOW_GRAPH", workflow_agent.build_workflow_graph())
    response = client.post(f"/api/v1/agents/workflow/applications/{scenario.application.id}", headers=admin_headers)
    assert response.status_code == 503
    run = db.query(AgentRun).one()
    db.refresh(run)
    assert run.status == "FAILED" and run.error == "RuntimeError: synthetic failure" and run.completed_at is not None
    assert [action.node_name for action in run.actions][-1] == "runtime"
    assert db.query(Notification).filter(Notification.notification_type == "AGENT_WORKFLOW").count() == 0  # never reached
    # A RUNNING run blocks a concurrent run for the same application.
    db.add(AgentRun(agent_type="INSURANCE_WORKFLOW", user_id=scenario.admin.id, application_id=scenario.application.id, status="RUNNING")); db.commit()
    assert client.post(f"/api/v1/agents/workflow/applications/{scenario.application.id}", headers=admin_headers).status_code == 409
    generator.close()


def test_workflow_bounded_retry_recovers_from_transient_failure(client, monkeypatch, fast_retries):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    original = workflow_agent.coordinate_processing
    calls = {"count": 0}

    def flaky(state):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OperationalError("SELECT 1", {}, ConnectionError("connection reset"))
        return original(state)
    monkeypatch.setattr(workflow_agent, "coordinate_processing", flaky)
    monkeypatch.setattr(workflow_agent, "WORKFLOW_GRAPH", workflow_agent.build_workflow_graph())
    body = _workflow(client, db, scenario).json()
    assert body["status"] == "WAITING_PATIENT" and calls["count"] == 2
    retries = db.query(AgentAction).filter(AgentAction.run_id == UUID(body["run_id"]), AgentAction.status == "RETRYING").all()
    assert len(retries) == 1 and retries[0].node_name == "coordinate_processing" and retries[0].error == "OperationalError: database operation failed"
    generator.close()


def test_workflow_bounded_retry_stops_at_attempt_limit(client, monkeypatch, fast_retries):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    calls = {"count": 0}

    def always_down(state):
        calls["count"] += 1
        raise OperationalError("SELECT 1", {}, ConnectionError("database unavailable"))
    monkeypatch.setattr(workflow_agent, "coordinate_processing", always_down)
    monkeypatch.setattr(workflow_agent, "WORKFLOW_GRAPH", workflow_agent.build_workflow_graph())
    response = _workflow(client, db, scenario)
    assert response.status_code == 503
    assert calls["count"] == get_settings().agent_max_node_attempts == 3
    run = db.query(AgentRun).one()
    db.refresh(run)
    assert run.status == "FAILED"
    assert db.query(AgentAction).filter(AgentAction.run_id == run.id, AgentAction.status == "RETRYING").count() == 2
    generator.close()


def test_workflow_human_review_interruption_and_resume(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    awaiting = add_document(db, scenario, document_type="IDENTITY_PROOF", requirement="IDENTITY_PROOF", status=DocumentStatus.PROCESSED)
    add_document(db, scenario, document_type="HOSPITAL_BILL", requirement="HOSPITAL_BILL", status=DocumentStatus.VERIFIED)
    admin_headers = headers(db, scenario.admin)
    interrupted = _workflow(client, db, scenario).json()
    assert interrupted["status"] == "WAITING_HUMAN"
    # Resuming before a human decision interrupts again; the old run is marked RESUMED.
    again = client.post(f"/api/v1/agents/workflow/runs/{interrupted['run_id']}/resume", headers=admin_headers).json()
    assert again["status"] == "WAITING_HUMAN" and again["parent_run_id"] == interrupted["run_id"]
    assert db.get(AgentRun, UUID(interrupted["run_id"])).status == "RESUMED"
    assert client.post(f"/api/v1/agents/workflow/runs/{interrupted['run_id']}/resume", headers=admin_headers).status_code == 409
    # Only an authorized human records the decision, through the document review API.
    assert client.patch(f"/api/v1/documents/{awaiting.id}/review", json={"status": "VERIFIED"}, headers=admin_headers).status_code == 200
    resumed = client.post(f"/api/v1/agents/workflow/runs/{again['run_id']}/resume", headers=admin_headers).json()
    assert resumed["status"] == "COMPLETED" and resumed["eligibility"]["status"] == "ELIGIBLE" and resumed["parent_run_id"] == again["run_id"]
    assert client.post(f"/api/v1/agents/workflow/runs/{resumed['run_id']}/resume", headers=admin_headers).status_code == 409
    assert client.post(f"/api/v1/agents/workflow/runs/{again['run_id']}/resume", headers=headers(db, scenario.patient_user)).status_code == 403
    generator.close()


def test_workflow_does_not_act_on_closed_applications(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    scenario.application.status = ApplicationStatus.APPROVED; db.commit()
    body = _workflow(client, db, scenario).json()
    assert body["route"] == "closed" and body["notifications_created"] == 0 and db.query(EligibilityCheck).count() == 0
    generator.close()


def test_agent_tables_relationships(client):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    _chat(client, db, scenario.patient_user, "hello")
    conversation = db.query(AgentConversation).one()
    assert db.query(AgentConversationMessage).filter(AgentConversationMessage.conversation_id == conversation.id).count() == 2
    assert db.query(Patient).count() == 1 and db.query(PolicyVersion).count() == 1
    generator.close()
