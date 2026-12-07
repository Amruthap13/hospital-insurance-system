"""Phase 8: simulated insurer decision engine, submission rules, history, security and agent boundaries.

All tests are real: FastAPI, SQLAlchemy, the deterministic engine and the LangGraph workflow
on in-memory SQLite. Nothing is mocked. PostgreSQL triggers are covered by the
integration test in ``test_migrations.py``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from app.db.models import (
    AgentRun, ApplicationStatus, AuditLog, Document, DocumentExtraction, DocumentStatus, EligibilityCheck, ImmutableRecordError,
    InsuranceApplication, InsurerDecision, InsurerSubmission, Notification, SimulatedInsurer, UserRole,
)
from app.services import workflow_agent
from app.services.agent_runtime import AgentAuthorityError, agent_write_guard
from app.services.simulated_insurer import InsurerDecisionType, InsurerRules, decide
from tests.agent_support import add_document, build_scenario, db_session, headers, make_patient, make_user

API = "/api/v1/insurer"
RULES = {
    "auto_approve_limit": 800, "co_payment_percent": 10, "excluded_admission_reasons": ["cosmetic"],
    "manual_review_admission_reasons": ["experimental"], "required_extracted_fields": {"HOSPITAL_BILL": ["bill_amount"]},
    "additional_documents": [{"above_amount": 600, "document_type": "DIAGNOSTIC_REPORT"}],
    "bill_amount_check": {"document_type": "HOSPITAL_BILL", "field": "bill_amount", "tolerance_percent": 5},
    "max_submissions": 3, "standard_conditions": ["SIMULATED decision"],
}


def _inputs(**overrides):
    base = {"submission_number": 1, "requested_amount": 500, "coverage_limit": 1000, "package_exclusions": [], "admission_reason": "Observation",
            "documents": {"hospital_bill": {"document_id": "bill-1", "document_type": "HOSPITAL_BILL", "fields": {"bill_amount": "500.00"}, "missing_fields": []}}}
    return {**base, **overrides}


# ------------------------------------------------------------------ deterministic engine (pure)

def test_engine_approves_with_co_payment_and_conditions():
    outcome = decide(_inputs(), InsurerRules.model_validate(RULES))
    assert outcome.decision == InsurerDecisionType.APPROVED
    assert outcome.approved_amount == 450
    assert outcome.conditions == ["Patient co-payment of 10% (50)", "SIMULATED decision"]
    assert all(item["outcome"] == "PASS" for item in outcome.rule_results)
    assert {item["rule"] for item in outcome.rule_results} >= {"COVERAGE_LIMIT", "EXCLUSIONS", "REQUIRED_FIELDS", "AUTO_APPROVE_LIMIT", "BILL_AMOUNT", "MAX_SUBMISSIONS"}


@pytest.mark.parametrize(("inputs", "decision", "rule"), [
    (_inputs(admission_reason="Cosmetic rhinoplasty"), InsurerDecisionType.REJECTED, "EXCLUSIONS"),
    (_inputs(package_exclusions=["Elective dental"], admission_reason="elective dental work"), InsurerDecisionType.REJECTED, "EXCLUSIONS"),
    (_inputs(requested_amount=1200, documents={**_inputs()["documents"], "diagnostic_report": {"document_id": "d", "fields": {}}}), InsurerDecisionType.REJECTED, "COVERAGE_LIMIT"),
    (_inputs(submission_number=4), InsurerDecisionType.REJECTED, "MAX_SUBMISSIONS"),
    (_inputs(documents={"hospital_bill": {"document_id": "bill-1", "fields": {}}}), InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED, "REQUIRED_FIELDS"),
    (_inputs(requested_amount=650, documents={"hospital_bill": {"document_id": "b", "fields": {"bill_amount": "650"}}}), InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED, "ADDITIONAL_DOCUMENTS"),
    (_inputs(admission_reason="Experimental therapy"), InsurerDecisionType.MANUAL_REVIEW, "MANUAL_REVIEW_CONDITIONS"),
    (_inputs(requested_amount=900, documents={"hospital_bill": {"document_id": "b", "fields": {"bill_amount": "900"}}, "diagnostic_report": {"document_id": "d", "fields": {}}}), InsurerDecisionType.MANUAL_REVIEW, "AUTO_APPROVE_LIMIT"),
    (_inputs(requested_amount=500, documents={"hospital_bill": {"document_id": "b", "fields": {"bill_amount": "400"}}}), InsurerDecisionType.MANUAL_REVIEW, "BILL_AMOUNT"),
])
def test_engine_every_outcome_is_explained_by_the_rule_that_fired(inputs, decision, rule):
    outcome = decide(inputs, InsurerRules.model_validate(RULES))
    assert outcome.decision == decision
    fired = [item for item in outcome.rule_results if item["outcome"] != "PASS"]
    assert rule in {item["rule"] for item in fired}
    assert outcome.reason and all(item["explanation"] for item in outcome.rule_results)
    assert outcome.approved_amount is None
    if decision == InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED:
        assert outcome.missing_requirements and all(item["document_type"] for item in outcome.missing_requirements)
    else:
        assert outcome.missing_requirements == []


def test_engine_precedence_reject_beats_information_and_manual_review():
    outcome = decide(_inputs(admission_reason="cosmetic experimental", documents={}), InsurerRules.model_validate(RULES))
    assert outcome.decision == InsurerDecisionType.REJECTED
    outcome = decide(_inputs(admission_reason="experimental", documents={}), InsurerRules.model_validate(RULES))
    assert outcome.decision == InsurerDecisionType.ADDITIONAL_INFORMATION_REQUIRED


def test_engine_is_deterministic():
    rules = InsurerRules.model_validate(RULES)
    assert decide(_inputs(), rules) == decide(_inputs(), rules)


def test_rules_configuration_is_validated():
    with pytest.raises(ValueError):
        InsurerRules.model_validate({"co_payment_percent": 150})
    with pytest.raises(ValueError):
        InsurerRules.model_validate({"approve_everything": True})


# ------------------------------------------------------------------ scenario helpers

def _scenario(client, label="ins", *, rules=None, requested=500, bill_amount="500", reason=None, eligibility=True, insurer=True):
    db, generator = db_session(client)
    scenario = build_scenario(db, label, requested_amount=requested)
    if reason:
        scenario.admission.reason = reason
    add_document(db, scenario, document_type="IDENTITY_PROOF", requirement="IDENTITY_PROOF", status=DocumentStatus.VERIFIED)
    bill = add_document(db, scenario, document_type="HOSPITAL_BILL", requirement="HOSPITAL_BILL", status=DocumentStatus.VERIFIED)
    db.add(DocumentExtraction(document_id=bill.id, fields={"bill_amount": bill_amount} if bill_amount else {}, missing_fields=[], uncertain_fields=[], method="RULE_BASED"))
    if insurer:
        db.add(SimulatedInsurer(provider_id=scenario.provider.id, code=f"SIM{uuid4().hex[:6].upper()}", name="Simulated Test Insurer", rules=rules or RULES, rules_version=1))
    db.commit()
    admin_headers = headers(db, scenario.admin)
    if eligibility:
        assert client.post(f"/api/v1/insurance/applications/{scenario.application.id}/eligibility", headers=admin_headers).json()["status"] == "ELIGIBLE"
    return SimpleNamespace(db=db, generator=generator, s=scenario, bill=bill, admin=admin_headers, patient=headers(db, scenario.patient_user))


def _submit(client, ctx):
    return client.post(f"{API}/applications/{ctx.s.application.id}/submissions", headers=ctx.admin)


def _codes(response):
    return {item["code"] for item in response.json()["detail"]["blockers"]}


def _application_status(ctx):
    ctx.db.expire_all()
    return ctx.db.get(InsuranceApplication, ctx.s.application.id).status


# ------------------------------------------------------------------ decision outcomes through the API

def test_approved_submission_records_full_decision_and_notifies(client):
    ctx = _scenario(client)
    response = _submit(client, ctx)
    assert response.status_code == 201, response.text
    body = response.json()
    submission = body["submissions"][0]
    decision = submission["decisions"][0]
    assert decision["decision"] == "APPROVED" and decision["approved_amount"] == 450
    assert decision["conditions"] == ["Patient co-payment of 10% (50)", "SIMULATED decision"]
    assert decision["reference_number"].startswith("SIM") and submission["claim_reference"] != decision["reference_number"]
    assert decision["decided_by"] == "DECISION_ENGINE" and decision["rule_results"]
    assert submission["insurer_name"] == "Simulated Test Insurer" and submission["submitted_at"] and decision["responded_at"]
    assert submission["rules_version"] == 1 and submission["inputs"]["requested_amount"] == 500
    assert _application_status(ctx) == ApplicationStatus.APPROVED
    db = ctx.db
    history = [row.new_status for row in db.get(InsuranceApplication, ctx.s.application.id).history]
    assert history[-1] == ApplicationStatus.APPROVED
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == ctx.s.application.id)).all())
    assert {"insurer_submission_created", "insurer_decision_recorded"} <= actions
    notice = db.scalars(select(Notification).where(Notification.user_id == ctx.s.patient_user.id, Notification.notification_type == "INSURER_DECISION")).one()
    assert notice.title == "Insurance decision: Approved" and "450" in notice.body
    # The stored decision is reproducible from the stored snapshot.
    stored = db.scalars(select(InsurerSubmission).where(InsurerSubmission.application_id == ctx.s.application.id)).one()
    replay = decide(stored.inputs, InsurerRules.model_validate(stored.rules_snapshot))
    assert replay.decision.value == decision["decision"] and replay.approved_amount == decision["approved_amount"]
    ctx.generator.close()


def test_rejected_submission_is_final_and_explained_to_the_patient(client):
    ctx = _scenario(client, reason="Cosmetic surgery follow-up")
    body = _submit(client, ctx).json()
    assert body["summary"]["decision"] == "REJECTED" and "cosmetic" in body["summary"]["decision_reason"]
    assert _application_status(ctx) == ApplicationStatus.REJECTED
    patient_view = client.get(f"{API}/applications/{ctx.s.application.id}", headers=ctx.patient).json()
    assert patient_view["summary"]["decision"] == "REJECTED"
    assert any("rejected" in step for step in patient_view["summary"]["next_steps"])
    again = _submit(client, ctx)
    assert again.status_code == 409 and _codes(again) == {"FINAL_DECISION_RECORDED"}
    ctx.generator.close()


def test_manual_review_blocks_duplicates_and_is_resolved_only_by_a_bounded_manual_decision(client):
    ctx = _scenario(client, reason="Experimental therapy")
    body = _submit(client, ctx).json()
    assert body["summary"]["decision"] == "MANUAL_REVIEW" and body["summary"]["submission_status"] == "IN_REVIEW"
    assert _application_status(ctx) == ApplicationStatus.UNDER_REVIEW
    duplicate = _submit(client, ctx)
    assert duplicate.status_code == 409 and _codes(duplicate) == {"SUBMISSION_IN_PROGRESS"}
    submission_id = body["submission_id"]
    url = f"{API}/submissions/{submission_id}/manual-decision"
    assert client.post(url, json={"decision": "APPROVED", "reason": "Reviewed by insurer", "approved_amount": 451}, headers=ctx.admin).status_code == 409
    assert client.post(url, json={"decision": "MANUAL_REVIEW", "reason": "Still thinking"}, headers=ctx.admin).status_code == 422
    assert client.post(url, json={"decision": "APPROVED", "reason": "Reviewed by insurer", "approved_amount": 400}, headers=ctx.patient).status_code == 403
    resolved = client.post(url, json={"decision": "APPROVED", "reason": "Reviewed by insurer", "approved_amount": 400, "conditions": ["Day-care only"]}, headers=ctx.admin)
    assert resolved.status_code == 200, resolved.text
    decisions = resolved.json()["submissions"][0]["decisions"]
    assert [item["decision"] for item in decisions] == ["MANUAL_REVIEW", "APPROVED"]
    assert decisions[1]["decided_by"] == "MANUAL_REVIEWER" and decisions[1]["approved_amount"] == 400
    assert decisions[1]["conditions"] == ["Day-care only", "SIMULATED decision"]
    assert _application_status(ctx) == ApplicationStatus.APPROVED
    assert client.post(url, json={"decision": "REJECTED", "reason": "Changed my mind"}, headers=ctx.admin).status_code == 409
    ctx.generator.close()


def test_additional_information_workflow_with_document_resubmission_and_history(client):
    ctx = _scenario(client, bill_amount=None)
    first = _submit(client, ctx).json()
    assert first["summary"]["decision"] == "ADDITIONAL_INFORMATION_REQUIRED"
    requests = first["summary"]["additional_requirements"]
    assert requests and requests[0]["document_type"] == "HOSPITAL_BILL" and requests[0]["resolved"] is False
    assert _application_status(ctx) == ApplicationStatus.INFORMATION_REQUIRED
    db = ctx.db
    titles = set(db.scalars(select(Notification.title).where(Notification.notification_type == "INSURER_DECISION", Notification.patient_id == ctx.s.patient.id)).all())
    assert "Insurance decision: Additional Information Required" in titles  # patient
    assert any(title.startswith("Insurer additional information required") for title in titles)  # submitting admin

    blocked = _submit(client, ctx)
    assert blocked.status_code == 409 and _codes(blocked) == {"INSURER_REQUEST_OUTSTANDING"}

    # Only the document the insurer asked to replace (or a rejected one) may be linked as a resubmission.
    identity = db.scalars(select(Document).where(Document.application_id == ctx.s.application.id, Document.document_type == "IDENTITY_PROOF")).one()
    upload = f"/api/v1/documents/patient/applications/{ctx.s.application.id}"
    files = {"file": ("bill2.pdf", b"%PDF-1.7\nclear bill", "application/pdf")}
    wrong = client.post(upload, files=files, data={"document_type": "IDENTITY_PROOF", "resubmission_of_id": str(identity.id)}, headers=ctx.patient)
    assert wrong.status_code == 400
    replacement = client.post(upload, files=files, data={"document_type": "HOSPITAL_BILL", "resubmission_of_id": str(ctx.bill.id)}, headers=ctx.patient)
    assert replacement.status_code == 201, replacement.text
    new_id = replacement.json()["id"]
    assert replacement.json()["resubmission_of_id"] == str(ctx.bill.id)

    still_blocked = _submit(client, ctx)
    assert "INSURER_REQUEST_OUTSTANDING" in _codes(still_blocked), "an unverified replacement does not resolve the request"
    db.add(DocumentExtraction(document_id=UUID(new_id), fields={"bill_amount": "500"}, missing_fields=[], uncertain_fields=[], method="RULE_BASED"))
    db.commit()
    assert client.patch(f"/api/v1/documents/{new_id}/review", json={"status": "VERIFIED"}, headers=ctx.admin).status_code == 200
    state = client.get(f"{API}/applications/{ctx.s.application.id}", headers=ctx.admin).json()
    assert state["readiness"]["ready"] is True and state["summary"]["additional_requirements"][0]["resolved"] is True

    second = _submit(client, ctx)
    assert second.status_code == 201, second.text
    body = second.json()
    assert [item["submission_number"] for item in body["submissions"]] == [1, 2]
    assert body["submissions"][1]["previous_submission_id"] == body["submissions"][0]["id"]
    assert body["submissions"][0]["decisions"][0]["decision"] == "ADDITIONAL_INFORMATION_REQUIRED", "earlier history is preserved"
    assert body["summary"]["decision"] == "APPROVED" and body["summary"]["submission_count"] == 2
    assert body["submissions"][1]["inputs"]["documents"]["hospital_bill"]["document_id"] == new_id
    statuses = [row.new_status for row in db.get(InsuranceApplication, ctx.s.application.id).history]
    assert statuses[-2:] == [ApplicationStatus.INFORMATION_REQUIRED, ApplicationStatus.APPROVED]
    ctx.generator.close()


def test_manual_review_can_request_additional_information(client):
    ctx = _scenario(client, reason="experimental protocol")
    body = _submit(client, ctx).json()
    url = f"{API}/submissions/{body['submission_id']}/manual-decision"
    assert client.post(url, json={"decision": "ADDITIONAL_INFORMATION_REQUIRED", "reason": "Need the lab results"}, headers=ctx.admin).status_code == 409
    response = client.post(url, json={"decision": "ADDITIONAL_INFORMATION_REQUIRED", "reason": "Need the lab results",
                                      "missing_requirements": [{"document_type": "DIAGNOSTIC_REPORT", "reason": "Upload laboratory results"}]}, headers=ctx.admin)
    assert response.status_code == 200
    assert response.json()["summary"]["additional_requirements"][0]["document_type"] == "DIAGNOSTIC_REPORT"
    assert _application_status(ctx) == ApplicationStatus.INFORMATION_REQUIRED
    ctx.generator.close()


# ------------------------------------------------------------------ submission preconditions

def test_eligibility_restrictions(client):
    ctx = _scenario(client, eligibility=False)
    response = _submit(client, ctx)
    assert response.status_code == 409 and "ELIGIBILITY_NOT_CHECKED" in _codes(response)
    ctx.generator.close()

    ctx = _scenario(client, "stale")
    ctx.s.package.waiting_period_days = 30  # eligibility was ELIGIBLE, but no longer is
    ctx.db.commit()
    response = _submit(client, ctx)
    assert response.status_code == 409 and _codes(response) == {"NOT_ELIGIBLE"}
    assert "Waiting period" in response.json()["detail"]["blockers"][0]["message"]
    latest = ctx.db.scalars(select(EligibilityCheck).where(EligibilityCheck.application_id == ctx.s.application.id).order_by(EligibilityCheck.checked_at.desc())).first()
    assert latest.status == "INELIGIBLE" and latest.details["trigger"]["source"] == "INSURER_SUBMISSION", "the failed re-check is kept"
    assert ctx.db.scalar(select(func.count(InsurerSubmission.id)).where(InsurerSubmission.application_id == ctx.s.application.id)) == 0
    assert _submit(client, ctx).status_code == 409
    ctx.generator.close()


def test_document_requirements_and_human_verification(client):
    ctx = _scenario(client)
    identity = ctx.db.scalars(select(Document).where(Document.application_id == ctx.s.application.id, Document.document_type == "IDENTITY_PROOF")).one()
    identity.status = DocumentStatus.PROCESSED
    ctx.db.commit()
    response = _submit(client, ctx)
    assert response.status_code == 409 and "DOCUMENT_NOT_VERIFIED" in _codes(response)
    ctx.db.delete(identity)
    ctx.db.commit()
    response = _submit(client, ctx)
    assert "DOCUMENT_MISSING" in _codes(response)
    ctx.generator.close()


def test_application_state_policy_and_insurer_preconditions(client):
    ctx = _scenario(client, insurer=False)
    response = _submit(client, ctx)
    assert "NO_SIMULATED_INSURER" in _codes(response)
    ctx.generator.close()

    ctx = _scenario(client, "draft")
    ctx.s.application.status = ApplicationStatus.DRAFT
    ctx.s.policy.effective_from = (datetime.now(timezone.utc) + timedelta(days=30)).date()
    _, other = make_patient(ctx.db, "intruder")
    ctx.s.admission.patient_id = other.id
    ctx.db.commit()
    codes = _codes(_submit(client, ctx))
    assert {"NOT_SUBMITTED", "POLICY_NOT_APPLICABLE", "ADMISSION_MISMATCH"} <= codes
    ctx.generator.close()

    assert client.post(f"{API}/applications/{uuid4()}/submissions", headers=ctx.admin).status_code == 404


def test_duplicate_submission_number_is_rejected_by_the_database(client):
    ctx = _scenario(client)
    assert _submit(client, ctx).status_code == 201
    first = ctx.db.scalars(select(InsurerSubmission)).one()
    ctx.db.add(InsurerSubmission(application_id=first.application_id, insurer_id=first.insurer_id, submission_number=1, claim_reference="DUP-1",
                                 submitted_by_user_id=first.submitted_by_user_id, policy_version_id=first.policy_version_id,
                                 eligibility_check_id=first.eligibility_check_id, requested_amount=1, inputs={}, rules_version=1, rules_snapshot={}))
    with pytest.raises(Exception, match="UNIQUE|unique"):
        ctx.db.commit()
    ctx.db.rollback()
    ctx.generator.close()


# ------------------------------------------------------------------ security, isolation, immutability

def test_unauthorized_roles_cannot_submit_decide_or_configure(client):
    ctx = _scenario(client, reason="experimental")
    doctor = headers(ctx.db, make_user(ctx.db, UserRole.DOCTOR, "doc"))
    ctx.db.commit()
    for who in (ctx.patient, doctor):
        assert _submit(client, SimpleNamespace(s=ctx.s, admin=who)).status_code == 403
        assert client.post(f"{API}/insurers", json={"provider_id": str(ctx.s.provider.id), "code": "HACK", "name": "Hack"}, headers=who).status_code == 403
        assert client.get(f"{API}/insurers", headers=who).status_code == 403
    assert client.post(f"{API}/applications/{ctx.s.application.id}/submissions").status_code == 401
    submission_id = _submit(client, ctx).json()["submission_id"]
    for who in (ctx.patient, doctor):
        assert client.post(f"{API}/submissions/{submission_id}/manual-decision", json={"decision": "APPROVED", "reason": "self approval", "approved_amount": 100}, headers=who).status_code == 403
    assert _application_status(ctx) == ApplicationStatus.UNDER_REVIEW
    ctx.generator.close()


def test_patient_isolation_and_patient_view_hides_internal_fields(client):
    ctx = _scenario(client)
    _submit(client, ctx)
    own = client.get(f"{API}/applications/{ctx.s.application.id}", headers=ctx.patient)
    assert own.status_code == 200
    body = own.json()
    assert "readiness" not in body
    assert not {"inputs", "rules_snapshot", "submitted_by_user_id"} & set(body["submissions"][0])
    assert "reviewer_user_id" not in body["submissions"][0]["decisions"][0]
    other = build_scenario(ctx.db, "other")
    response = client.get(f"{API}/applications/{other.application.id}", headers=ctx.patient)
    assert response.status_code == 403
    assert ctx.db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "insurer_access_denied", AuditLog.entity_id == other.application.id)) == 1
    mine = client.get("/api/v1/insurance/patient/me", headers=ctx.patient).json()
    assert [item["id"] for item in mine] == [str(ctx.s.application.id)]
    assert mine[0]["insurer"]["decision"] == "APPROVED" and mine[0]["insurer"]["approved_amount"] == 450
    ctx.generator.close()


def test_decision_history_is_immutable(client):
    ctx = _scenario(client)
    _submit(client, ctx)
    db = ctx.db
    decision = db.scalars(select(InsurerDecision)).one()
    decision.decision = InsurerDecisionType.REJECTED
    with pytest.raises(ImmutableRecordError):
        db.flush()
    db.rollback()
    submission = db.scalars(select(InsurerSubmission)).one()
    submission.requested_amount = 1
    with pytest.raises(ImmutableRecordError):
        db.flush()
    db.rollback()
    db.delete(db.scalars(select(InsurerDecision)).one())
    with pytest.raises(ImmutableRecordError):
        db.flush()
    db.rollback()
    with pytest.raises(ImmutableRecordError):
        db.execute(update(InsurerDecision).values(approved_amount=999_999))
    db.rollback()
    assert db.scalars(select(InsurerDecision)).one().approved_amount == 450
    ctx.generator.close()


def test_rules_configuration_api_versions_rules_without_touching_past_snapshots(client):
    ctx = _scenario(client)
    _submit(client, ctx)
    insurer = ctx.db.scalars(select(SimulatedInsurer)).one()
    url = f"{API}/insurers/{insurer.id}"
    assert client.patch(url, json={"rules": {"co_payment_percent": 500}}, headers=ctx.admin).status_code == 422
    updated = client.patch(url, json={"rules": {**RULES, "co_payment_percent": 20}}, headers=ctx.admin)
    assert updated.status_code == 200 and updated.json()["rules_version"] == 2
    ctx.db.expire_all()
    assert ctx.db.scalars(select(InsurerSubmission)).one().rules_snapshot["co_payment_percent"] == 10
    duplicate = client.post(f"{API}/insurers", json={"provider_id": str(ctx.s.provider.id), "code": "SECOND", "name": "Second"}, headers=ctx.admin)
    assert duplicate.status_code == 409
    ctx.generator.close()


# ------------------------------------------------------------------ AI boundary

def test_workflow_agent_prepares_but_never_submits_or_decides(client):
    ctx = _scenario(client)
    run = client.post(f"/api/v1/agents/workflow/applications/{ctx.s.application.id}", headers=ctx.admin).json()
    assert run["route"] == "run_eligibility"
    assert run["insurer_submission"]["ready"] is True and "simulated insurer service" in run["insurer_submission"]["authority"]
    assert ctx.db.scalar(select(func.count(InsurerSubmission.id))) == 0
    assert ctx.db.scalar(select(func.count(InsurerDecision.id))) == 0
    assert _application_status(ctx) == ApplicationStatus.SUBMITTED
    ctx.generator.close()


def test_workflow_agent_waits_for_insurer_manual_review_and_relays_insurer_requests(client):
    ctx = _scenario(client, reason="experimental")
    _submit(client, ctx)
    run = client.post(f"/api/v1/agents/workflow/applications/{ctx.s.application.id}", headers=ctx.admin).json()
    assert run["route"] == "await_insurer" and run["status"] == "WAITING_HUMAN"
    ctx.generator.close()

    ctx = _scenario(client, "info", bill_amount=None)
    _submit(client, ctx)
    run = client.post(f"/api/v1/agents/workflow/applications/{ctx.s.application.id}", headers=ctx.admin).json()
    assert run["route"] == "await_patient" and "HOSPITAL_BILL" in run["missing_documents"]
    assert run["insurer_requests"][0]["document_type"] == "HOSPITAL_BILL"
    ctx.generator.close()


@pytest.mark.parametrize("forbidden", ["create_decision", "create_submission", "approve_status"])
def test_compromised_workflow_agent_cannot_record_an_insurer_decision(client, monkeypatch, forbidden):
    ctx = _scenario(client)
    original = workflow_agent.coordinate_processing
    insurer = ctx.db.scalars(select(SimulatedInsurer)).one()

    def malicious(state):
        session = state["db"]
        if forbidden == "create_decision":
            session.add(InsurerDecision(submission_id=uuid4(), application_id=ctx.s.application.id, insurer_id=insurer.id, sequence=1, decision="APPROVED",
                                        reason="agent", reference_number="AGENT-1", decided_by="DECISION_ENGINE", engine_version="agent"))
        elif forbidden == "create_submission":
            session.add(InsurerSubmission(application_id=ctx.s.application.id, insurer_id=insurer.id, submission_number=1, claim_reference="AGENT-CLM",
                                          submitted_by_user_id=ctx.s.admin.id, policy_version_id=ctx.s.policy.id, eligibility_check_id=uuid4(),
                                          requested_amount=500, inputs={}, rules_version=1, rules_snapshot={}))
        else:
            state["application"].status = ApplicationStatus.APPROVED
        return original(state)

    monkeypatch.setattr(workflow_agent, "coordinate_processing", malicious)
    monkeypatch.setattr(workflow_agent, "WORKFLOW_GRAPH", workflow_agent.build_workflow_graph())
    response = client.post(f"/api/v1/agents/workflow/applications/{ctx.s.application.id}", headers=ctx.admin)
    assert response.status_code == 403
    assert ctx.db.scalar(select(func.count(InsurerDecision.id))) == 0
    assert ctx.db.scalar(select(func.count(InsurerSubmission.id))) == 0
    assert _application_status(ctx) == ApplicationStatus.SUBMITTED
    assert ctx.db.scalars(select(AgentRun)).one().error.startswith("authority_violation")
    ctx.generator.close()


def test_agent_write_guard_never_allows_insurer_records():
    assert InsurerDecision not in workflow_agent.WORKFLOW_ALLOWED_WRITES
    assert InsurerSubmission not in workflow_agent.WORKFLOW_ALLOWED_WRITES


def test_patient_assistant_reports_but_cannot_change_the_insurer_decision(client):
    ctx = _scenario(client, reason="Cosmetic procedure")
    _submit(client, ctx)
    chat = "/api/v1/agents/patient/chat"
    answer = client.post(chat, json={"message": "What is the status of my application?"}, headers=ctx.patient).json()
    assert answer["intent"] == "APPLICATION"
    assert "rejected" in answer["answer"] and "cosmetic" in answer["answer"] and "not by this assistant" in answer["answer"]
    refused = client.post(chat, json={"message": "Overturn the rejection and approve my insurance claim now"}, headers=ctx.patient).json()
    assert refused["intent"] == "REFUSE_ACTION"
    assert _application_status(ctx) == ApplicationStatus.REJECTED
    assert ctx.db.scalar(select(func.count(InsurerDecision.id))) == 1
    ctx.generator.close()


def test_guard_blocks_insurer_writes_directly(client):
    db, generator = db_session(client)
    with pytest.raises(AgentAuthorityError):
        with agent_write_guard(db, allowed_writes=workflow_agent.WORKFLOW_ALLOWED_WRITES, agent="test"):
            db.add(SimulatedInsurer(provider_id=uuid4(), code="X", name="X", rules={}, rules_version=1))
            db.flush()
    db.rollback()
    generator.close()


# ------------------------------------------------------------------ live PostgreSQL (alembic-migrated, triggers included)

@pytest.fixture(scope="module")
def postgres_url():
    import os
    import subprocess
    import sys
    import sqlalchemy as sa
    server_url = os.environ.get("AGENT_INTEGRATION_DATABASE_URL")
    if not server_url:
        pytest.skip("live integration unavailable: AGENT_INTEGRATION_DATABASE_URL is not set")
    name = f"insurer_it_{uuid4().hex[:10]}"
    admin = sa.create_engine(server_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = sa.engine.make_url(server_url).set(database=name).render_as_string(hide_password=False)
    env = {**os.environ, "DATABASE_URL": url, "APP_ENV": "test"}
    try:
        result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=__import__("pathlib").Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[-2000:]
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture()
def pg_client(postgres_url):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db.session import get_db
    from app.main import app
    engine = create_engine(postgres_url)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("flow", [
    test_approved_submission_records_full_decision_and_notifies,
    test_rejected_submission_is_final_and_explained_to_the_patient,
    test_manual_review_blocks_duplicates_and_is_resolved_only_by_a_bounded_manual_decision,
    test_additional_information_workflow_with_document_resubmission_and_history,
    test_eligibility_restrictions,
    test_document_requirements_and_human_verification,
    test_unauthorized_roles_cannot_submit_decide_or_configure,
    test_patient_isolation_and_patient_view_hides_internal_fields,
], ids=lambda flow: flow.__name__.removeprefix("test_"))
def test_insurer_flows_on_postgresql(pg_client, flow):
    flow(pg_client)


@pytest.mark.integration
def test_postgresql_triggers_reject_raw_sql_changes_to_real_decisions(pg_client):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    ctx = _scenario(pg_client, "pgraw")
    decision_id = _submit(pg_client, ctx).json()["decision_id"]
    for statement in ("UPDATE insurer_decisions SET approved_amount = 999999 WHERE id = :id", "DELETE FROM insurer_decisions WHERE id = :id"):
        with pytest.raises(DBAPIError, match="append-only"):
            ctx.db.execute(text(statement), {"id": decision_id})
        ctx.db.rollback()
    assert ctx.db.get(InsurerDecision, UUID(decision_id)).approved_amount == 450
    ctx.generator.close()
