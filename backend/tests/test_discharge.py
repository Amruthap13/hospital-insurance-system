"""Phase 9: discharge management.

Clinical readiness, administrative validation, billing, insurance outcomes, exceptions,
authorization, patient isolation, append-only history, notifications and agent boundaries.
All tests are real (FastAPI + SQLAlchemy + the Phase 8 insurer engine on in-memory SQLite);
nothing is mocked. PostgreSQL triggers and concurrency are covered by the integration tests
at the end of this module and in ``test_migrations.py``.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from app.db.models import (
    Admission, AdmissionStatus, AuditLog, BillingStatement, ClinicalNote, Discharge, DischargeEvent, Doctor, ImmutableRecordError,
    Notification, Treatment, TreatmentStatus, TreatmentStatusHistory, UserRole,
)
from app.services.agent_runtime import AgentAuthorityError, agent_write_guard
from app.services.discharge import DischargeRules
from app.services.patient_agent import classify_intent
from app.services.workflow_agent import WORKFLOW_ALLOWED_WRITES
from tests.agent_support import db_session, headers, make_patient, make_user
from tests.test_simulated_insurer import _scenario as _insurer_scenario
from tests.test_simulated_insurer import _submit as _insurer_submit

API = "/api/v1/discharge"
NOTES = {
    "FINAL_DIAGNOSIS": "Community-acquired pneumonia, resolved",
    "TREATMENT_SUMMARY": "Five days of IV antibiotics followed by oral therapy",
    "DISCHARGE_RECOMMENDATION": "Follow up with the primary care physician in one week",
    "DISCHARGE_SUMMARY": "Admitted with pneumonia; improved on antibiotics; afebrile for 48 hours.",
    "DISCHARGE_INSTRUCTIONS": "Complete the oral antibiotics, rest, and return if the fever recurs.",
}
ADMIN_REQUIREMENTS = ("PHARMACY_CLEARANCE", "BELONGINGS_RETURNED")


# ------------------------------------------------------------------ scenario helpers

def _base(client, label="dis"):
    """A patient with an active admission and no insurance application (self-pay)."""
    db, generator = db_session(client)
    admin = make_user(db, UserRole.ADMIN, f"{label}-admin")
    patient_user, patient = make_patient(db, label)
    admission = Admission(patient=patient, status=AdmissionStatus.ADMITTED, reason="Pneumonia observation", admitted_at=datetime.now(timezone.utc))
    db.add(admission)
    db.commit()
    return SimpleNamespace(db=db, generator=generator, admin_user=admin, admin=headers(db, admin), patient_user=patient_user, patient=patient,
                           admission=admission, patient_headers=headers(db, patient_user))


INSURER_SETUP = {"APPROVED": {}, "REJECTED": {"reason": "Cosmetic rhinoplasty"}, "MANUAL_REVIEW": {"reason": "Experimental therapy"},
                 "ADDITIONAL_INFORMATION_REQUIRED": {"bill_amount": None}, "NOT_SUBMITTED": {}}


def _insured(client, label, outcome):
    """A Phase 8 scenario whose application received the given simulated-insurer outcome."""
    ctx = _insurer_scenario(client, label, **INSURER_SETUP[outcome])
    if outcome != "NOT_SUBMITTED":
        decision = _insurer_submit(client, ctx).json()["submissions"][-1]["decisions"][-1]
        assert decision["decision"] == outcome
    return SimpleNamespace(db=ctx.db, generator=ctx.generator, admin_user=ctx.s.admin, admin=ctx.admin, patient_user=ctx.s.patient_user,
                           patient=ctx.s.patient, admission=ctx.s.admission, patient_headers=ctx.patient)


def _doctor(client, ctx, label="doc", assign=True):
    user = make_user(ctx.db, UserRole.DOCTOR, label)
    doctor = Doctor(user=user, license_number=f"LIC-{uuid4().hex[:8]}")
    ctx.db.add(doctor)
    ctx.db.commit()
    if assign:
        assert client.post("/api/v1/admin/assignments", json={"doctor_id": str(doctor.id), "patient_id": str(ctx.patient.id)}, headers=ctx.admin).status_code == 201
    return SimpleNamespace(user=user, doctor=doctor, headers=headers(ctx.db, user))


def _treatment(client, ctx, doc, *, start=True, diagnosis="Pneumonia"):
    response = client.post(f"/api/v1/doctor/patients/{ctx.patient.id}/treatments",
                           json={"diagnosis": diagnosis, "treatment_plan": "Antibiotics", "admission_id": str(ctx.admission.id)}, headers=doc.headers)
    assert response.status_code == 201, response.text
    if start:
        assert client.patch(f"/api/v1/doctor/treatments/{response.json()['id']}/status", json={"status": "TREATMENT_ONGOING"}, headers=doc.headers).status_code == 200
    return response.json()["id"]


def _notes(client, ctx, doc, notes=None):
    for note_type, content in (notes or NOTES).items():
        response = client.post(f"{API}/doctor/admissions/{ctx.admission.id}/notes", json={"note_type": note_type, "content": content}, headers=doc.headers)
        assert response.status_code == 201, response.text


def _ready(client, ctx, doc):
    return client.post(f"{API}/doctor/admissions/{ctx.admission.id}/ready", json={"notes": "Afebrile for 48 hours"}, headers=doc.headers)


def _clinically_ready(client, ctx, label="doc"):
    doc = _doctor(client, ctx, label)
    _treatment(client, ctx, doc)
    _notes(client, ctx, doc)
    response = _ready(client, ctx, doc)
    assert response.status_code == 200, response.text
    assert response.json()["clinically_ready"] is True
    return doc


def _view(client, ctx):
    response = client.get(f"{API}/admin/admissions/{ctx.admission.id}", headers=ctx.admin)
    assert response.status_code == 200, response.text
    return response.json()


def _check(view, code):
    return next(item for item in view["evaluation"]["checks"] if item["code"] == code)


def _bill(client, ctx, *amounts):
    items = [{"description": f"Charge {index + 1}", "amount": amount} for index, amount in enumerate(amounts)]
    return client.post(f"{API}/admin/admissions/{ctx.admission.id}/billing", json={"line_items": items}, headers=ctx.admin)


def _pay(client, ctx, amount, method="CARD"):
    return client.post(f"{API}/admin/admissions/{ctx.admission.id}/payments", json={"amount": amount, "method": method, "reference": "RCPT-1"}, headers=ctx.admin)


def _resolve_all(client, ctx):
    for code in ADMIN_REQUIREMENTS:
        response = client.post(f"{API}/admin/admissions/{ctx.admission.id}/requirements/{code}/resolve", json={"notes": "Done"}, headers=ctx.admin)
        assert response.status_code == 200, response.text


def _complete(client, ctx, notes="Discharged home"):
    return client.post(f"{API}/admin/admissions/{ctx.admission.id}/complete", json={"administrative_notes": notes}, headers=ctx.admin)


def _exception(client, ctx, code, reason="Clinically necessary discharge; liability explained to the patient"):
    return client.post(f"{API}/admin/admissions/{ctx.admission.id}/exceptions", json={"code": code, "reason": reason}, headers=ctx.admin)


def _blockers(response):
    return {item["code"] for item in response.json()["detail"]["blockers"]}


def _notifications(ctx, user):
    ctx.db.expire_all()
    return list(ctx.db.scalars(select(Notification).where(Notification.user_id == user.id, Notification.notification_type == "DISCHARGE")).all())


def _audit(ctx, action):
    ctx.db.expire_all()
    return list(ctx.db.scalars(select(AuditLog).where(AuditLog.action == action)).all())


# ------------------------------------------------------------------ end-to-end

def test_full_self_pay_discharge_persists_complete_record_and_history(client):
    ctx = _base(client, "full")
    doc = _clinically_ready(client, ctx)
    assert _bill(client, ctx, 800, 200).status_code == 201
    assert _pay(client, ctx, 1000).status_code == 201
    _resolve_all(client, ctx)
    view = _view(client, ctx)
    assert view["evaluation"]["ready"] is True and view["evaluation"]["blockers"] == []
    assert _check(view, "INSURANCE")["passed"] and "self-pay" in _check(view, "INSURANCE")["message"]

    response = _complete(client, ctx)
    assert response.status_code == 200, response.text
    record = response.json()["discharge"]
    assert record["reference_number"].startswith("DSC-") and record["status"] == "COMPLETED"
    assert record["final_diagnosis"] == NOTES["FINAL_DIAGNOSIS"] and record["treatment_summary"] == NOTES["TREATMENT_SUMMARY"]
    assert record["discharge_instructions"] == NOTES["DISCHARGE_INSTRUCTIONS"] and record["summary"] == NOTES["DISCHARGE_SUMMARY"]
    assert record["discharge_recommendations"] == NOTES["DISCHARGE_RECOMMENDATION"]
    assert record["billing"]["total_amount"] == 1000 and record["billing"]["balance"] == 0 and record["billing"]["paid_amount"] == 1000
    assert record["insurance"]["outcome"] == "NO_APPLICATION" and record["insurance_decision_reference"] is None
    assert record["discharged_by"] == "Full-Admin Synthetic" and record["doctor_name"] == "Doc Synthetic"
    assert record["validation"]["policy_version"] == 0 and all(item["satisfied"] for item in record["validation"]["checks"])

    ctx.db.expire_all()
    admission = ctx.db.get(Admission, ctx.admission.id)
    assert admission.status == "DISCHARGED" and admission.discharged_at is not None
    treatment = ctx.db.scalars(select(Treatment).where(Treatment.admission_id == admission.id)).one()
    assert treatment.status == "DISCHARGED" and treatment.completed_at is not None
    history = [(item.previous_status, item.status) for item in sorted(treatment.status_history, key=lambda entry: entry.created_at)]
    assert history == [(None, "ADMITTED"), ("ADMITTED", "TREATMENT_ONGOING"), ("TREATMENT_ONGOING", "READY_FOR_DISCHARGE"), ("READY_FOR_DISCHARGE", "DISCHARGED")]
    events = [item["event_type"] for item in response.json()["events"]]
    assert events[0] == "CLINICALLY_READY" and events[-1] == "DISCHARGE_COMPLETED"
    assert {"BILLING_RECORDED", "PAYMENT_RECORDED", "REQUIREMENT_RESOLVED"} <= set(events)
    assert response.json()["evaluation"]["state"] == "DISCHARGED"

    patient_titles = [item.title for item in _notifications(ctx, ctx.patient_user)]
    assert "Ready for discharge" in patient_titles and "You have been discharged" in patient_titles
    assert any(item.title.startswith("Patient discharged") for item in _notifications(ctx, doc.user))
    assert any(item.title.startswith("Patient ready for discharge") for item in _notifications(ctx, ctx.admin_user))
    assert _audit(ctx, "discharge_completed")

    patient = client.get(f"{API}/patient/me", headers=ctx.patient_headers).json()[0]
    assert patient["discharged"] is True and patient["state"] == "DISCHARGED" and patient["outstanding"] == []
    assert patient["discharge"]["discharge_instructions"] == NOTES["DISCHARGE_INSTRUCTIONS"]
    assert patient["billing"]["balance"] == 0 and patient["treatments"][0]["status"] == "DISCHARGED"
    history_list = client.get(f"{API}/admin/history", headers=ctx.admin).json()
    assert [item["reference_number"] for item in history_list] == [record["reference_number"]]
    ctx.generator.close()


# ------------------------------------------------------------------ clinical readiness

def test_clinical_readiness_requires_assignment_started_treatment_and_records(client):
    ctx = _base(client, "clin")
    outsider = _doctor(client, ctx, "outsider", assign=False)
    doc = _doctor(client, ctx, "clinician")
    treatment_id = _treatment(client, ctx, doc, start=False)

    denied = client.post(f"{API}/doctor/admissions/{ctx.admission.id}/notes", json={"note_type": "FINAL_DIAGNOSIS", "content": "Wrong doctor"}, headers=outsider.headers)
    assert denied.status_code == 403 and _audit(ctx, "discharge_access_denied")
    assert client.get(f"{API}/doctor/patients/{ctx.patient.id}/admissions", headers=outsider.headers).status_code == 403

    assert _ready(client, ctx, doc).status_code == 409  # treatment not started
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}/status", json={"status": "TREATMENT_ONGOING"}, headers=doc.headers).status_code == 200
    missing = _ready(client, ctx, doc)
    assert missing.status_code == 409 and _blockers(missing) == {"CLINICAL_RECORDS", "DISCHARGE_DOCUMENTATION"}
    legacy = client.patch(f"/api/v1/doctor/treatments/{treatment_id}/status", json={"status": "READY_FOR_DISCHARGE"}, headers=doc.headers)
    assert legacy.status_code == 409 and _blockers(legacy) == {"CLINICAL_RECORDS", "DISCHARGE_DOCUMENTATION"}

    _notes(client, ctx, doc)
    ready = _ready(client, ctx, doc)
    assert ready.status_code == 200 and ready.json()["state"] == "CLINICALLY_READY"
    assert all(item["passed"] for item in ready.json()["clinical_checks"])
    assert _ready(client, ctx, doc).status_code == 409  # already ready
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}/status", json={"status": "DISCHARGED"}, headers=doc.headers).status_code == 400
    assert any(item.title.startswith("Patient ready for discharge") for item in _notifications(ctx, ctx.admin_user))
    assert any(item.title == "Ready for discharge" for item in _notifications(ctx, ctx.patient_user))
    ctx.generator.close()


def test_every_treating_doctor_must_mark_their_own_treatment_ready(client):
    ctx = _base(client, "multi")
    first, second = _doctor(client, ctx, "first"), _doctor(client, ctx, "second")
    _treatment(client, ctx, first, diagnosis="Pneumonia")
    second_treatment = _treatment(client, ctx, second, diagnosis="Atrial fibrillation")
    _notes(client, ctx, first)
    response = _ready(client, ctx, first)
    assert response.status_code == 200 and response.json()["clinically_ready"] is False
    assert "Atrial fibrillation" in next(item for item in response.json()["clinical_checks"] if item["code"] == "CLINICALLY_READY")["message"]
    # The first doctor cannot change the second doctor's treatment.
    assert client.patch(f"/api/v1/doctor/treatments/{second_treatment}/status", json={"status": "READY_FOR_DISCHARGE"}, headers=first.headers).status_code == 403
    assert not _notifications(ctx, ctx.patient_user)
    assert _ready(client, ctx, second).json()["clinically_ready"] is True
    assert [item.title for item in _notifications(ctx, ctx.patient_user)] == ["Ready for discharge"]
    ctx.generator.close()


def test_readiness_can_be_withdrawn_and_history_is_kept(client):
    ctx = _base(client, "revoke")
    doc = _clinically_ready(client, ctx)
    assert client.post(f"{API}/doctor/admissions/{ctx.admission.id}/revoke-readiness", json={"reason": "New fever"}, headers=doc.headers).status_code == 200
    view = _view(client, ctx)
    assert view["evaluation"]["state"] == "IN_TREATMENT" and not view["evaluation"]["clinically_ready"]
    assert [item["event_type"] for item in view["events"]] == ["CLINICALLY_READY", "READINESS_REVOKED"]
    statuses = [item["status"] for item in view["treatments"][0]["status_history"]]
    assert statuses == ["ADMITTED", "TREATMENT_ONGOING", "READY_FOR_DISCHARGE", "TREATMENT_ONGOING"]
    assert any(item.title == "Discharge readiness withdrawn" for item in _notifications(ctx, ctx.patient_user))
    _bill(client, ctx, 100); _pay(client, ctx, 100); _resolve_all(client, ctx)
    refused = _complete(client, ctx)
    assert refused.status_code == 409 and _blockers(refused) == {"CLINICALLY_READY"}
    assert _audit(ctx, "discharge_refused")
    assert _ready(client, ctx, doc).status_code == 200 and _complete(client, ctx).status_code == 200
    ctx.generator.close()


def test_clinical_records_are_superseded_never_overwritten(client):
    ctx = _base(client, "notes")
    doc = _doctor(client, ctx)
    treatment_id = _treatment(client, ctx, doc)
    _notes(client, ctx, doc, {"FINAL_DIAGNOSIS": "Suspected pneumonia"})
    _notes(client, ctx, doc, {"FINAL_DIAGNOSIS": "Confirmed lobar pneumonia"})
    view = client.get(f"{API}/doctor/patients/{ctx.patient.id}/admissions", headers=doc.headers).json()[0]
    history = [item for item in view["note_history"] if item["note_type"] == "FINAL_DIAGNOSIS"]
    assert [item["content"] for item in history] == ["Suspected pneumonia", "Confirmed lobar pneumonia"]
    assert history[1]["supersedes_id"] == history[0]["id"] and view["current_notes"]["FINAL_DIAGNOSIS"]["content"] == "Confirmed lobar pneumonia"
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}", json={"diagnosis": "Lobar pneumonia"}, headers=doc.headers).status_code == 200
    revision = client.get(f"{API}/doctor/patients/{ctx.patient.id}/admissions", headers=doc.headers).json()[0]["note_history"][-1]
    assert revision["note_type"] == "TREATMENT_REVISION" and "Previous diagnosis: Pneumonia" in revision["content"]
    system_only = client.post(f"{API}/doctor/admissions/{ctx.admission.id}/notes", json={"note_type": "TREATMENT_REVISION", "content": "forged"}, headers=doc.headers)
    assert system_only.status_code == 422
    ctx.generator.close()


def test_discharge_summary_upload_and_download_isolation(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.discharge.get_settings", lambda: SimpleNamespace(storage_dir=str(tmp_path)))
    ctx = _base(client, "upload")
    doc = _doctor(client, ctx)
    _treatment(client, ctx, doc)
    rejected = client.post(f"{API}/doctor/admissions/{ctx.admission.id}/summary-document", files={"file": ("summary.txt", b"text", "text/plain")}, headers=doc.headers)
    assert rejected.status_code == 415
    uploaded = client.post(f"{API}/doctor/admissions/{ctx.admission.id}/summary-document", data={"summary": "Signed discharge summary"},
                           files={"file": ("summary.pdf", b"%PDF-1.4 synthetic", "application/pdf")}, headers=doc.headers)
    assert uploaded.status_code == 201, uploaded.text
    note = uploaded.json()["current_notes"]["DISCHARGE_SUMMARY"]
    assert note["document_name"] == "summary.pdf" and note["content"] == "Signed discharge summary"
    url = f"{API}/documents/{note['document_id']}/download"
    assert client.get(url, headers=ctx.patient_headers).content == b"%PDF-1.4 synthetic"
    assert client.get(url, headers=doc.headers).status_code == 200 and client.get(url, headers=ctx.admin).status_code == 200
    other_user, _other = make_patient(ctx.db, "other-upload")
    ctx.db.commit()
    assert client.get(url, headers=headers(ctx.db, other_user)).status_code == 403
    outsider = _doctor(client, ctx, "outsider", assign=False)
    assert client.get(url, headers=outsider.headers).status_code == 403
    patient_view = client.get(f"{API}/patient/me", headers=ctx.patient_headers).json()[0]
    assert patient_view["clinical_notes"]["DISCHARGE_SUMMARY"]["document_id"] == note["document_id"]
    ctx.generator.close()


# ------------------------------------------------------------------ billing

def test_billing_statements_are_versioned_and_payments_validated(client):
    ctx = _base(client, "bill")
    assert _pay(client, ctx, 50).status_code == 409  # no bill yet
    assert client.post(f"{API}/admin/admissions/{ctx.admission.id}/billing", json={"line_items": []}, headers=ctx.admin).status_code == 422
    assert _bill(client, ctx, 1000).status_code == 201
    view = _bill(client, ctx, 1000, 200).json()
    billing = view["evaluation"]["billing"]
    assert billing["statement"]["version"] == 2 and billing["statement_versions"] == 2 and billing["total_amount"] == 1200
    over = _pay(client, ctx, 1201)
    assert over.status_code == 409 and "exceeds" in over.json()["detail"]
    assert client.post(f"{API}/admin/admissions/{ctx.admission.id}/payments", json={"amount": 0, "method": "CASH"}, headers=ctx.admin).status_code == 422
    view = _pay(client, ctx, 700, "BANK_TRANSFER").json()
    assert view["evaluation"]["billing"]["balance"] == 500 and not _check(view, "BILLING_SETTLED")["passed"]
    assert "500 outstanding" in _check(view, "BILLING_SETTLED")["message"]
    ctx.db.expire_all()
    assert [item.version for item in ctx.db.scalars(select(BillingStatement).where(BillingStatement.admission_id == ctx.admission.id)).all()] == [1, 2]
    patient = client.get(f"{API}/patient/me", headers=ctx.patient_headers).json()[0]
    assert "Outstanding balance to settle: 500." in patient["outstanding"] and patient["billing"]["paid_amount"] == 700
    assert [item.title for item in _notifications(ctx, ctx.patient_user)].count("Hospital bill recorded") == 2
    ctx.generator.close()


# ------------------------------------------------------------------ insurance outcomes

def test_approved_insurance_covers_the_bill_and_is_referenced_in_the_record(client):
    ctx = _insured(client, "dis-approved", "APPROVED")
    _clinically_ready(client, ctx)
    view = _bill(client, ctx, 1000).json()
    billing = view["evaluation"]["billing"]
    assert billing["insurer_covered_amount"] == 450 and billing["patient_responsibility"] == 550 and billing["insurance_action"] == "COVERED"
    assert _check(view, "INSURANCE")["passed"]
    _pay(client, ctx, 550); _resolve_all(client, ctx)
    record = _complete(client, ctx).json()["discharge"]
    assert record["insurance"]["outcome"] == "APPROVED" and record["insurance_decision_reference"] == view["evaluation"]["insurance"]["decision_reference"]
    assert record["insurance_decision_reference"].startswith("SIM") and record["billing"]["insurer_covered_amount"] == 450
    ctx.db.expire_all()
    stored = ctx.db.scalar(select(Discharge).where(Discharge.admission_id == ctx.admission.id))
    assert stored.insurance_decision_id is not None and stored.insurance_application_id is not None
    ctx.generator.close()


def test_rejected_insurance_makes_the_patient_responsible_without_blocking_discharge(client):
    ctx = _insured(client, "dis-rejected", "REJECTED")
    _clinically_ready(client, ctx)
    view = _bill(client, ctx, 300).json()
    assert _check(view, "INSURANCE")["passed"] and "rejected" in _check(view, "INSURANCE")["message"]
    assert view["evaluation"]["billing"]["insurer_covered_amount"] == 0 and view["evaluation"]["billing"]["balance"] == 300
    _pay(client, ctx, 300); _resolve_all(client, ctx)
    assert _complete(client, ctx).status_code == 200
    ctx.generator.close()


@pytest.mark.parametrize("outcome", ["MANUAL_REVIEW", "ADDITIONAL_INFORMATION_REQUIRED", "NOT_SUBMITTED"])
def test_pending_insurance_needs_an_authorized_exception_but_never_blocks_clinical_readiness(client, outcome):
    ctx = _insured(client, f"dis-{outcome[:6].lower()}", outcome)
    _clinically_ready(client, ctx)  # clinical readiness is unaffected by insurance
    _bill(client, ctx, 400); _pay(client, ctx, 400); _resolve_all(client, ctx)
    view = _view(client, ctx)
    insurance = _check(view, "INSURANCE")
    assert not insurance["passed"] and insurance["exception_allowed"] and "authorized exception" in insurance["message"]
    refused = _complete(client, ctx)
    assert refused.status_code == 409 and _blockers(refused) == {"INSURANCE"}
    assert _exception(client, ctx, "INSURANCE", reason="short").status_code == 422
    assert _exception(client, ctx, "INSURANCE").status_code == 201
    assert _exception(client, ctx, "INSURANCE").status_code == 409  # already authorized
    record = _complete(client, ctx).json()["discharge"]
    exception = next(item for item in record["validation"]["checks"] if item["code"] == "INSURANCE")["exception"]
    assert exception["event_type"] == "EXCEPTION_AUTHORIZED" and "Clinically necessary" in exception["notes"]
    assert record["insurance"]["outcome"] == outcome and _audit(ctx, "discharge_exception_authorized")
    ctx.generator.close()


# ------------------------------------------------------------------ exceptions and policy

def test_exceptions_never_waive_clinical_requirements_and_follow_policy(client):
    ctx = _base(client, "exc")
    doc = _doctor(client, ctx)
    _treatment(client, ctx, doc)
    clinical = _exception(client, ctx, "CLINICALLY_READY")
    assert clinical.status_code == 403 and "Clinical requirements cannot be waived" in clinical.json()["detail"]
    assert _exception(client, ctx, "CLINICAL_RECORDS").status_code == 403
    assert _audit(ctx, "discharge_exception_refused")
    assert _exception(client, ctx, "UNKNOWN_CODE").status_code == 404
    assert _exception(client, ctx, "INSURANCE").status_code == 409  # self-pay already passes
    assert _exception(client, ctx, "BILLING_SETTLED").status_code == 201  # e.g. a payment plan
    rules = DischargeRules().model_dump(mode="json")
    rules["exception_categories"] = ["INSURANCE"]
    assert client.put(f"{API}/policy", json={"rules": rules}, headers=ctx.admin).status_code == 200
    assert _exception(client, ctx, "PHARMACY_CLEARANCE").status_code == 403
    ctx.generator.close()


def test_discharge_policy_is_configurable_validated_and_versioned(client):
    ctx = _base(client, "policy")
    doc = _clinically_ready(client, ctx)
    default = client.get(f"{API}/policy", headers=ctx.admin).json()
    assert default["rules_version"] == 0 and default["is_default"] is True
    invalid = DischargeRules().model_dump(mode="json")
    invalid["insurance_outcomes"]["REJECTED"] = "COVERED"
    response = client.put(f"{API}/policy", json={"rules": invalid}, headers=ctx.admin)
    assert response.status_code == 422 and "APPROVED" in str(response.json())
    for bad in ({"required_clinical_notes": ["TREATMENT_REVISION"]}, {"approve_everything": True}, {"insurance_outcomes": {"APPROVED": "COVERED"}}):
        assert client.put(f"{API}/policy", json={"rules": bad}, headers=ctx.admin).status_code == 422
    assert client.put(f"{API}/policy", json={"rules": {}}, headers=doc.headers).status_code == 403
    relaxed = DischargeRules(require_billing_statement=False, require_settled_balance=False, administrative_requirements=[]).model_dump(mode="json")
    saved = client.put(f"{API}/policy", json={"rules": relaxed}, headers=ctx.admin).json()
    assert saved["rules_version"] == 1 and saved["is_default"] is False
    view = _view(client, ctx)
    assert view["evaluation"]["ready"] is True and view["evaluation"]["policy_version"] == 1
    record = _complete(client, ctx).json()["discharge"]
    assert record["validation"]["policy_version"] == 1 and record["validation"]["rules"]["require_billing_statement"] is False
    assert _audit(ctx, "discharge_policy_updated")
    ctx.generator.close()


# ------------------------------------------------------------------ authorization, isolation, duplicates

def test_role_authorization_matrix(client):
    ctx = _base(client, "authz")
    doc = _clinically_ready(client, ctx)
    admission = ctx.admission.id
    admin_only = [("get", f"{API}/admin/queue", None), ("get", f"{API}/admin/history", None), ("get", f"{API}/admin/admissions/{admission}", None),
                  ("post", f"{API}/admin/admissions/{admission}/billing", {"line_items": [{"description": "x", "amount": 1}]}),
                  ("post", f"{API}/admin/admissions/{admission}/payments", {"amount": 1, "method": "CASH"}),
                  ("post", f"{API}/admin/admissions/{admission}/requirements/PHARMACY_CLEARANCE/resolve", {}),
                  ("post", f"{API}/admin/admissions/{admission}/exceptions", {"code": "INSURANCE", "reason": "A long enough reason"}),
                  ("post", f"{API}/admin/admissions/{admission}/complete", {}), ("get", f"{API}/policy", None)]
    for method, url, body in admin_only:
        for caller in (doc.headers, ctx.patient_headers):
            response = getattr(client, method)(url, headers=caller, **({"json": body} if body is not None else {}))
            assert response.status_code == 403, (url, response.status_code)
    doctor_only = [f"{API}/doctor/admissions/{admission}/notes", f"{API}/doctor/admissions/{admission}/ready", f"{API}/doctor/admissions/{admission}/revoke-readiness"]
    for url in doctor_only:
        for caller in (ctx.admin, ctx.patient_headers):
            assert client.post(url, json={"note_type": "FINAL_DIAGNOSIS", "content": "x" * 5, "reason": "xxxxx"}, headers=caller).status_code == 403
    assert client.get(f"{API}/patient/me", headers=ctx.admin).status_code == 403
    assert client.get(f"{API}/notifications", headers=ctx.patient_headers).status_code == 403
    assert client.get(f"{API}/admin/queue").status_code == 401
    ctx.generator.close()


def test_patients_only_see_their_own_discharge_information(client):
    ctx = _base(client, "iso")
    _clinically_ready(client, ctx)
    _bill(client, ctx, 250)
    other_user, other = make_patient(ctx.db, "iso-other")
    ctx.db.add(Admission(patient=other, status=AdmissionStatus.ADMITTED, reason="Other admission", admitted_at=datetime.now(timezone.utc)))
    ctx.db.commit()
    mine = client.get(f"{API}/patient/me", headers=ctx.patient_headers).json()
    theirs = client.get(f"{API}/patient/me", headers=headers(ctx.db, other_user)).json()
    assert [item["admission_id"] for item in mine] == [str(ctx.admission.id)]
    assert len(theirs) == 1 and theirs[0]["admission_id"] != str(ctx.admission.id) and theirs[0]["billing"]["total_amount"] is None
    item = mine[0]
    assert item["clinically_ready"] is True and item["discharged"] is False
    assert item["clinical_notes"]["DISCHARGE_INSTRUCTIONS"]["content"] == NOTES["DISCHARGE_INSTRUCTIONS"]
    for internal in ("checks", "blockers", "validation", "events", "note_history", "patient_id", "medical_record_number"):
        assert internal not in item
    assert "Pending hospital step: Discharge medication dispensed and reconciled by pharmacy." in item["outstanding"]
    ctx.generator.close()


def test_duplicate_discharge_and_post_discharge_changes_are_refused(client):
    ctx = _base(client, "dup")
    doc = _clinically_ready(client, ctx)
    treatment_id = ctx.db.scalar(select(Treatment.id).where(Treatment.admission_id == ctx.admission.id))
    _bill(client, ctx, 100); _pay(client, ctx, 100); _resolve_all(client, ctx)
    assert _complete(client, ctx).status_code == 200
    again = _complete(client, ctx)
    assert again.status_code == 409 and _blockers(again) == {"ALREADY_DISCHARGED"}
    assert _bill(client, ctx, 10).status_code == 409
    assert client.post(f"{API}/doctor/admissions/{ctx.admission.id}/notes", json={"note_type": "PROGRESS_NOTE", "content": "late note"}, headers=doc.headers).status_code == 409
    assert client.post(f"{API}/doctor/admissions/{ctx.admission.id}/revoke-readiness", json={"reason": "too late"}, headers=doc.headers).status_code == 409
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}", json={"diagnosis": "changed"}, headers=doc.headers).status_code == 409
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}/status", json={"status": "TREATMENT_ONGOING"}, headers=doc.headers).status_code == 400
    assert client.post(f"/api/v1/doctor/patients/{ctx.patient.id}/treatments", json={"diagnosis": "x", "treatment_plan": "y", "admission_id": str(ctx.admission.id)},
                       headers=doc.headers).status_code == 409
    ctx.db.expire_all()
    assert ctx.db.scalar(select(func.count(Discharge.id)).where(Discharge.admission_id == ctx.admission.id)) == 1
    ctx.generator.close()


def test_queue_orders_ready_patients_first_and_lists_blockers(client):
    waiting = _base(client, "queue-wait")
    ready = SimpleNamespace(**{**vars(_base(client, "queue-ready")), "admin": waiting.admin})
    _clinically_ready(client, ready)
    queue = client.get(f"{API}/admin/queue", headers=waiting.admin).json()
    assert [item["admission_id"] for item in queue[:2]] == [str(ready.admission.id), str(waiting.admission.id)]
    first = queue[0]
    assert first["clinically_ready"] and not first["ready"] and {"BILLING_STATEMENT", "PHARMACY_CLEARANCE"} <= {item["code"] for item in first["blockers"]}
    assert "CLINICALLY_READY" in {item["code"] for item in queue[1]["blockers"]}
    notifications = client.get(f"{API}/notifications", headers=waiting.admin).json()
    assert any(item["title"].startswith("Patient ready for discharge") for item in notifications)
    waiting.generator.close(); ready.generator.close()


# ------------------------------------------------------------------ append-only history and AI boundaries

def test_clinical_billing_and_discharge_history_is_append_only(client):
    ctx = _base(client, "immutable")
    _clinically_ready(client, ctx)
    _bill(client, ctx, 100); _pay(client, ctx, 100); _resolve_all(client, ctx)
    assert _complete(client, ctx).status_code == 200
    db = ctx.db
    db.expire_all()
    for model, field, value in ((ClinicalNote, "content", "rewritten"), (BillingStatement, "total_amount", 1), (DischargeEvent, "notes", "rewritten"),
                                (Discharge, "final_diagnosis", "rewritten"), (TreatmentStatusHistory, "notes", "rewritten")):
        record = db.scalars(select(model)).first()
        setattr(record, field, value)
        with pytest.raises(ImmutableRecordError):
            db.flush()
        db.rollback()
        with pytest.raises(ImmutableRecordError):
            db.delete(db.scalars(select(model)).first())
            db.flush()
        db.rollback()
    with pytest.raises(ImmutableRecordError):
        db.execute(update(Discharge).values(final_diagnosis="bulk"))
    db.rollback()
    ctx.generator.close()


def test_agents_cannot_diagnose_change_treatment_mark_ready_or_discharge(client):
    ctx = _base(client, "agent")
    doc = _doctor(client, ctx)
    treatment_id = UUID(_treatment(client, ctx, doc))
    db = ctx.db
    attempts = {
        "diagnose": lambda: db.add(ClinicalNote(patient_id=ctx.patient.id, admission_id=ctx.admission.id, author_user_id=doc.user.id, note_type="FINAL_DIAGNOSIS", content="agent")),
        "change treatment status": lambda: setattr(db.get(Treatment, treatment_id), "status", TreatmentStatus.READY_FOR_DISCHARGE.value),
        "mark clinically ready": lambda: db.add(DischargeEvent(admission_id=ctx.admission.id, patient_id=ctx.patient.id, event_type="CLINICALLY_READY", state="CLINICALLY_READY", actor_user_id=doc.user.id, details={})),
        "finalize discharge": lambda: db.add(Discharge(patient_id=ctx.patient.id, admission_id=ctx.admission.id, initiated_by_doctor_id=doc.doctor.id, summary="agent", status="COMPLETED")),
        "discharge admission": lambda: setattr(db.get(Admission, ctx.admission.id), "status", AdmissionStatus.DISCHARGED.value),
        "record bill": lambda: db.add(BillingStatement(admission_id=ctx.admission.id, patient_id=ctx.patient.id, version=1, line_items=[], total_amount=0, recorded_by_user_id=doc.user.id)),
    }
    for name, attempt in attempts.items():
        with agent_write_guard(db, allowed_writes=WORKFLOW_ALLOWED_WRITES, agent="workflow_agent"):
            attempt()
            with pytest.raises(AgentAuthorityError):
                db.flush()
        db.rollback()
    for question in ("Mark me ready for discharge", "Discharge me now", "Set my treatment status to ready for discharge", "Change my diagnosis"):
        assert classify_intent(question).startswith("REFUSE"), question
    db.expire_all()
    assert db.scalar(select(func.count(Discharge.id))) == 0 and db.scalar(select(func.count(ClinicalNote.id))) == 0
    ctx.generator.close()


# ------------------------------------------------------------------ PostgreSQL integration

@pytest.fixture(scope="module")
def postgres_url():
    """A disposable PostgreSQL database migrated to head (never the application database)."""
    import subprocess
    import sys
    from pathlib import Path

    import sqlalchemy as sa
    server_url = os.environ.get("AGENT_INTEGRATION_DATABASE_URL")
    if not server_url:
        pytest.skip("live integration unavailable: AGENT_INTEGRATION_DATABASE_URL is not set")
    name = f"discharge_it_{uuid4().hex[:10]}"
    admin = sa.create_engine(server_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = sa.engine.make_url(server_url).set(database=name).render_as_string(hide_password=False)
    env = {**os.environ, "DATABASE_URL": url, "APP_ENV": "test"}
    try:
        result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True)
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
def test_postgres_full_discharge_with_insurer_and_append_only_triggers(pg_client, postgres_url):
    import sqlalchemy as sa

    ctx = _insured(pg_client, f"pg-dis-{uuid4().hex[:4]}", "MANUAL_REVIEW")
    _clinically_ready(pg_client, ctx)
    _bill(pg_client, ctx, 900); _pay(pg_client, ctx, 900); _resolve_all(pg_client, ctx)
    assert _blockers(_complete(pg_client, ctx)) == {"INSURANCE"}
    assert _exception(pg_client, ctx, "INSURANCE").status_code == 201
    response = _complete(pg_client, ctx)
    assert response.status_code == 200, response.text
    reference = response.json()["discharge"]["reference_number"]
    assert _complete(pg_client, ctx).status_code == 409
    engine = sa.create_engine(postgres_url)
    try:
        for statement in (f"UPDATE discharges SET final_diagnosis = 'x' WHERE reference_number = '{reference}'",
                          f"DELETE FROM discharge_events WHERE admission_id = '{ctx.admission.id}'",
                          f"UPDATE clinical_notes SET content = 'x' WHERE admission_id = '{ctx.admission.id}'",
                          f"UPDATE billing_statements SET total_amount = 1 WHERE admission_id = '{ctx.admission.id}'",
                          f"DELETE FROM patient_payments WHERE admission_id = '{ctx.admission.id}'",
                          "UPDATE treatment_status_history SET notes = 'x'", "TRUNCATE discharges CASCADE"):
            with pytest.raises(sa.exc.DBAPIError, match="append-only"):
                with engine.begin() as connection:
                    connection.execute(sa.text(statement))
        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT final_diagnosis FROM discharges WHERE reference_number = :r"), {"r": reference}) == NOTES["FINAL_DIAGNOSIS"]
            assert connection.scalar(sa.text("SELECT status FROM admissions WHERE id = :a"), {"a": str(ctx.admission.id)}) == "DISCHARGED"
    finally:
        engine.dispose()
    ctx.generator.close()


@pytest.mark.integration
def test_postgres_concurrent_final_discharge_creates_one_record(pg_client, postgres_url):
    from concurrent.futures import ThreadPoolExecutor

    ctx = _base(pg_client, f"pg-race-{uuid4().hex[:4]}")
    _clinically_ready(pg_client, ctx)
    _bill(pg_client, ctx, 100); _pay(pg_client, ctx, 100); _resolve_all(pg_client, ctx)
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = sorted(pool.map(lambda _: _complete(pg_client, ctx).status_code, range(4)))
    assert codes.count(200) == 1 and set(codes[1:]) == {409}, codes
    ctx.db.expire_all()
    assert ctx.db.scalar(select(func.count(Discharge.id)).where(Discharge.admission_id == ctx.admission.id)) == 1
    ctx.generator.close()


@pytest.mark.integration
def test_postgres_concurrent_bills_and_payments_are_serialized(pg_client, postgres_url):
    """Writes lock the admission row: concurrent bills get distinct versions and concurrent payments never overpay."""
    from concurrent.futures import ThreadPoolExecutor

    from app.db.models import BillingStatement, PatientPayment

    ctx = _base(pg_client, f"pg-pay-{uuid4().hex[:4]}")
    _clinically_ready(pg_client, ctx)
    with ThreadPoolExecutor(max_workers=4) as pool:
        bill_codes = list(pool.map(lambda amount: _bill(pg_client, ctx, amount).status_code, (100, 100, 100, 100)))
    assert bill_codes == [201] * 4, bill_codes
    ctx.db.expire_all()
    versions = sorted(ctx.db.scalars(select(BillingStatement.version).where(BillingStatement.admission_id == ctx.admission.id)).all())
    assert versions == [1, 2, 3, 4]
    with ThreadPoolExecutor(max_workers=4) as pool:  # each 60 fits the balance of 100 alone, but only one may be accepted
        pay_codes = sorted(pool.map(lambda _: _pay(pg_client, ctx, 60).status_code, range(4)))
    assert pay_codes == [201, 409, 409, 409], pay_codes
    ctx.db.expire_all()
    assert ctx.db.scalar(select(func.sum(PatientPayment.amount)).where(PatientPayment.admission_id == ctx.admission.id)) == 60
    ctx.generator.close()
