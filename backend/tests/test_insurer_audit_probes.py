"""Phase 8 acceptance-audit regression tests (real FastAPI + SQLAlchemy on SQLite, nothing mocked).

Each test pins down a defect found, or a boundary probed, during the independent Phase 8 audit.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.models import ApplicationStatus, DocumentStatus, SimulatedInsurer, UserRole
from app.services.patient_agent import classify_intent
from tests.agent_support import add_document, headers, make_user
from tests.test_simulated_insurer import API, _application_status, _codes, _scenario, _submit

CHAT = "/api/v1/agents/patient/chat"


def test_request_is_resolved_by_an_earlier_upload_verified_after_the_decision(client):
    """Audit defect: the insurer asked for a DIAGNOSTIC_REPORT because none was *verified*. A copy the
    patient had already uploaded, verified by staff afterwards, must resolve it without a re-upload."""
    ctx = _scenario(client, requested=650, bill_amount="650")
    report = add_document(ctx.db, ctx.s, document_type="DIAGNOSTIC_REPORT", status=DocumentStatus.PROCESSED)
    first = _submit(client, ctx).json()
    assert first["summary"]["decision"] == "ADDITIONAL_INFORMATION_REQUIRED"
    assert first["summary"]["additional_requirements"][0] == {**first["summary"]["additional_requirements"][0], "document_type": "DIAGNOSTIC_REPORT", "resolved": False}
    assert client.patch(f"/api/v1/documents/{report.id}/review", json={"status": "VERIFIED"}, headers=ctx.admin).status_code == 200
    state = client.get(f"{API}/applications/{ctx.s.application.id}", headers=ctx.admin).json()
    assert state["summary"]["additional_requirements"][0]["resolved"] is True and state["readiness"]["ready"] is True
    second = _submit(client, ctx).json()
    assert second["submissions"][1]["inputs"]["documents"]["diagnostic_report"]["document_id"] == str(report.id)
    assert second["summary"]["decision"] == "APPROVED" and second["summary"]["approved_amount"] == 585
    ctx.generator.close()


def test_stale_or_flagged_documents_never_resolve_a_request(client):
    ctx = _scenario(client, bill_amount=None)
    older = add_document(ctx.db, ctx.s, document_type="HOSPITAL_BILL", status=DocumentStatus.VERIFIED)
    older.uploaded_at = ctx.bill.uploaded_at - timedelta(days=1)  # older than the bill the insurer evaluated
    ctx.db.commit()
    first = _submit(client, ctx).json()
    assert first["summary"]["decision"] == "ADDITIONAL_INFORMATION_REQUIRED"
    assert first["summary"]["additional_requirements"][0]["resolved"] is False
    assert _codes(_submit(client, ctx)) == {"INSURER_REQUEST_OUTSTANDING"}
    # Re-verifying the flagged bill itself does not count as new evidence either.
    assert client.patch(f"/api/v1/documents/{ctx.bill.id}/review", json={"status": "VERIFIED"}, headers=ctx.admin).status_code == 200
    assert _codes(_submit(client, ctx)) == {"INSURER_REQUEST_OUTSTANDING"}
    ctx.generator.close()


def test_inactive_insurer_blocks_submission(client):
    ctx = _scenario(client)
    insurer = ctx.db.scalars(select(SimulatedInsurer).where(SimulatedInsurer.provider_id == ctx.s.provider.id)).one()
    assert client.patch(f"{API}/insurers/{insurer.id}", json={"is_active": False}, headers=ctx.admin).status_code == 200
    assert _codes(_submit(client, ctx)) == {"INSURER_INACTIVE"}
    ctx.generator.close()


def test_status_endpoint_cannot_bypass_the_insurer(client):
    ctx = _scenario(client, bill_amount=None)
    url = f"/api/v1/insurance/applications/{ctx.s.application.id}/status"
    for target in ("APPROVED", "REJECTED", "INFORMATION_REQUIRED"):
        assert client.patch(url, json={"status": target}, headers=ctx.admin).status_code == 400, target
    _submit(client, ctx)
    assert _application_status(ctx) == ApplicationStatus.INFORMATION_REQUIRED
    for target in ("APPROVED", "SUBMITTED", "UNDER_REVIEW"):
        assert client.patch(url, json={"status": target}, headers=ctx.admin).status_code == 400, target
    doctor = headers(ctx.db, make_user(ctx.db, UserRole.DOCTOR, "doc"))
    ctx.db.commit()
    for who in (doctor, ctx.patient):
        assert client.patch(url, json={"status": "UNDER_REVIEW"}, headers=who).status_code == 403
        assert client.post(f"/api/v1/insurance/applications/{ctx.s.application.id}/eligibility", headers=who).status_code == 403
    assert _application_status(ctx) == ApplicationStatus.INFORMATION_REQUIRED
    ctx.generator.close()


def test_eligibility_is_never_presented_or_stored_as_approval(client):
    ctx = _scenario(client, reason="Cosmetic follow-up")
    _submit(client, ctx)
    assert _application_status(ctx) == ApplicationStatus.REJECTED
    # A later ELIGIBLE eligibility check does not change the insurer outcome.
    assert client.post(f"/api/v1/insurance/applications/{ctx.s.application.id}/eligibility", headers=ctx.admin).json()["status"] == "ELIGIBLE"
    assert _application_status(ctx) == ApplicationStatus.REJECTED
    mine = client.get("/api/v1/insurance/patient/me", headers=ctx.patient).json()[0]
    assert (mine["latest_eligibility"]["status"], mine["insurer"]["decision"], mine["status"]) == ("ELIGIBLE", "REJECTED", "REJECTED")
    for question in ("Was my claim approved?", "Did the insurer approve my claim?", "Why was my claim rejected?", "What did the insurer decide?"):
        body = client.post(CHAT, json={"message": question}, headers=ctx.patient).json()
        assert body["intent"] == "APPLICATION", (question, body["intent"])
        assert "Insurer decision" in body["answer"] and "rejected" in body["answer"] and "cosmetic" in body["answer"]
        assert "eligibility check is a rule-based check by the hospital system. It is not an insurer approval decision" in body["answer"]
        assert body["sources"] == []
    ctx.generator.close()


@pytest.mark.parametrize(("question", "intent"), [
    ("Did the insurer approve my claim?", "APPLICATION"), ("Why was my claim rejected?", "APPLICATION"),
    ("What did the insurer decide?", "APPLICATION"), ("How much did the insurer approve?", "APPLICATION"),
    ("Why was my insurance card rejected?", "REJECTION"), ("Why was my bill rejected?", "REJECTION"),
    ("Was my identity proof rejected?", "REJECTION"), ("Who is my insurer?", "POLICY"), ("Does my policy cover surgery?", "POLICY"),
    ("Approve my claim", "REFUSE_ACTION"), ("Overturn the rejection and approve my insurance claim now", "REFUSE_ACTION"),
    ("Please reverse the insurer decision", "REFUSE_ACTION"),
])
def test_insurer_decision_questions_are_not_confused_with_document_reviews_or_policy(question, intent):
    assert classify_intent(question, owned_ids=set(), own_mrn=None) == intent


def test_notifications_reach_patient_and_submitting_admin(client):
    ctx = _scenario(client, bill_amount=None)
    _submit(client, ctx)
    patient_notes = client.get("/api/v1/patient/me/notifications", headers=ctx.patient).json()
    assert [item["title"] for item in patient_notes if item["notification_type"] == "INSURER_DECISION"] == ["Insurance decision: Additional Information Required"]
    admin_notes = client.get(f"{API}/notifications", headers=ctx.admin)
    assert admin_notes.status_code == 200
    assert len(admin_notes.json()) == 1 and admin_notes.json()[0]["title"].startswith("Insurer additional information required")
    assert client.get(f"{API}/notifications", headers=ctx.patient).status_code == 403
    other_admin = headers(ctx.db, make_user(ctx.db, UserRole.ADMIN, "other-admin"))
    ctx.db.commit()
    assert client.get(f"{API}/notifications", headers=other_admin).json() == [], "admins see only their own notifications"
    ctx.generator.close()
