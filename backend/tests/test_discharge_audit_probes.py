"""Phase 9 acceptance-audit probes: regression tests for defects found during the independent audit.

Each test describes a defect the audit found, and the behaviour now required.
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Admission, DischargeEvent, DoctorPatientAssignment
from tests.test_discharge import (
    API, _base, _bill, _check, _clinically_ready, _complete, _doctor, _exception, _insured, _notes, _notifications, _pay, _ready,
    _resolve_all, _treatment, _view,
)


def test_summary_upload_rejects_files_whose_content_does_not_match_the_declared_type(client, monkeypatch, tmp_path):
    """Defect 1: Phase 5 checks file signatures; the discharge summary upload did not."""
    from types import SimpleNamespace
    monkeypatch.setattr("app.api.discharge.get_settings", lambda: SimpleNamespace(storage_dir=str(tmp_path)))
    ctx = _base(client, "probe-sig")
    doc = _doctor(client, ctx)
    _treatment(client, ctx, doc)
    forged = client.post(f"{API}/doctor/admissions/{ctx.admission.id}/summary-document",
                         files={"file": ("summary.pdf", b"MZ\x90\x00 not a pdf", "application/pdf")}, headers=doc.headers)
    assert forged.status_code == 415
    assert not list(tmp_path.rglob("*.pdf"))
    ctx.generator.close()


def test_an_exception_only_waives_the_condition_it_was_authorized_for(client):
    """Defect 2: an exception for a 50 balance used to waive any later balance (e.g. after a 5000 bill correction)."""
    ctx = _base(client, "probe-stale")
    _clinically_ready(client, ctx)
    _bill(client, ctx, 100); _pay(client, ctx, 50); _resolve_all(client, ctx)
    assert _exception(client, ctx, "BILLING_SETTLED", reason="Payment plan agreed for the remaining 50").status_code == 201
    assert _view(client, ctx)["evaluation"]["ready"] is True
    _bill(client, ctx, 5000)  # corrected bill: the waived balance no longer matches
    view = _view(client, ctx)
    settled = _check(view, "BILLING_SETTLED")
    assert settled["satisfied"] is False and settled["exception"] is None and settled["stale_exception"] is not None
    refused = _complete(client, ctx)
    assert refused.status_code == 409 and "BILLING_SETTLED" in {item["code"] for item in refused.json()["detail"]["blockers"]}
    assert _exception(client, ctx, "BILLING_SETTLED", reason="Payment plan re-agreed for the corrected balance").status_code == 201
    assert _complete(client, ctx).status_code == 200
    ctx.generator.close()


def test_insurance_exception_does_not_carry_over_to_a_different_insurer_outcome(client):
    ctx = _insured(client, "probe-insx", "NOT_SUBMITTED")
    _clinically_ready(client, ctx)
    _bill(client, ctx, 100); _pay(client, ctx, 100); _resolve_all(client, ctx)
    assert _exception(client, ctx, "INSURANCE", reason="Discharge before the claim is submitted").status_code == 201
    assert _check(_view(client, ctx), "INSURANCE")["satisfied"] is True
    from tests.test_simulated_insurer import _submit
    from types import SimpleNamespace
    # The application now goes to the insurer and lands in manual review: the earlier waiver no longer applies.
    ctx.db.expire_all()
    from app.db.models import InsuranceApplication
    application = ctx.db.scalar(select(InsuranceApplication).where(InsuranceApplication.admission_id == ctx.admission.id))
    ctx.db.get(Admission, ctx.admission.id).reason = "Experimental therapy"
    ctx.db.commit()
    decision = _submit(client, SimpleNamespace(s=SimpleNamespace(application=application), admin=ctx.admin)).json()["submissions"][-1]["decisions"][-1]["decision"]
    assert decision == "MANUAL_REVIEW"
    insurance = _check(_view(client, ctx), "INSURANCE")
    assert insurance["satisfied"] is False and insurance["stale_exception"]["details"]["basis"] == {"outcome": "NOT_SUBMITTED"}
    ctx.generator.close()


def test_adding_a_treatment_after_readiness_returns_the_admission_to_treatment(client):
    """Defect 3: a new treatment made the patient not ready, but the discharge history and the patient still said ready."""
    ctx = _base(client, "probe-newtx")
    doc = _clinically_ready(client, ctx)
    _treatment(client, ctx, doc, start=False, diagnosis="New complication")
    view = _view(client, ctx)
    assert view["evaluation"]["state"] == "IN_TREATMENT" and not view["evaluation"]["clinically_ready"]
    assert [item["event_type"] for item in view["events"]] == ["CLINICALLY_READY", "READINESS_REVOKED"]
    assert any(item.title == "Discharge readiness withdrawn" for item in _notifications(ctx, ctx.patient_user))
    queue_entry = next(item for item in client.get(f"{API}/admin/queue", headers=ctx.admin).json() if item["admission_id"] == str(ctx.admission.id))
    assert queue_entry["state"] == "IN_TREATMENT"
    ctx.generator.close()


def test_patients_do_not_see_staff_billing_notes(client):
    """Defect 4: the patient view exposed internal notes on bills and payments."""
    ctx = _base(client, "probe-notes")
    _clinically_ready(client, ctx)
    client.post(f"{API}/admin/admissions/{ctx.admission.id}/billing", json={"line_items": [{"description": "Room", "amount": 100}], "notes": "INTERNAL: discount approved by finance"}, headers=ctx.admin)
    client.post(f"{API}/admin/admissions/{ctx.admission.id}/payments", json={"amount": 100, "method": "CASH", "notes": "INTERNAL: paid by relative"}, headers=ctx.admin)
    _resolve_all(client, ctx)
    assert "INTERNAL" not in client.get(f"{API}/patient/me", headers=ctx.patient_headers).text
    assert _complete(client, ctx).status_code == 200
    assert "INTERNAL" not in client.get(f"{API}/patient/me", headers=ctx.patient_headers).text
    assert "INTERNAL" in client.get(f"{API}/admin/admissions/{ctx.admission.id}", headers=ctx.admin).text  # staff still see them
    ctx.generator.close()


def test_care_handover_lets_the_currently_assigned_doctor_complete_readiness(client):
    """Defect 5: when a treating doctor was unassigned, nobody could mark their treatment ready, and clinical requirements
    cannot be waived, so the patient could never be discharged."""
    ctx = _base(client, "probe-handover")
    leaving = _doctor(client, ctx, "leaving")
    _treatment(client, ctx, leaving, diagnosis="Pneumonia")
    _notes(client, ctx, leaving)
    assignment = ctx.db.scalar(select(DoctorPatientAssignment).where(DoctorPatientAssignment.doctor_id == leaving.doctor.id))
    assert client.delete(f"/api/v1/admin/assignments/{assignment.id}", headers=ctx.admin).status_code == 204
    assert _ready(client, ctx, leaving).status_code == 403  # no longer assigned
    taking_over = _doctor(client, ctx, "taking-over")
    response = _ready(client, ctx, taking_over)
    assert response.status_code == 200, response.text
    assert response.json()["clinically_ready"] is True
    treatment = response.json()["treatments"][0]
    assert treatment["status"] == "READY_FOR_DISCHARGE" and "handover" in treatment["status_history"][-1]["notes"].lower()
    # A doctor who is still assigned keeps ownership: a colleague cannot mark their treatment ready.
    ctx2 = _base(client, "probe-owner")
    owner, colleague = _doctor(client, ctx2, "owner"), _doctor(client, ctx2, "colleague")
    _treatment(client, ctx2, owner)
    _notes(client, ctx2, colleague)
    assert _ready(client, ctx2, colleague).status_code == 409
    ctx.generator.close(); ctx2.generator.close()


def test_discharge_events_record_the_state_at_each_step(client):
    ctx = _base(client, "probe-events")
    _clinically_ready(client, ctx)
    _bill(client, ctx, 10); _pay(client, ctx, 10); _resolve_all(client, ctx)
    assert _complete(client, ctx).status_code == 200
    ctx.db.expire_all()
    events = ctx.db.scalars(select(DischargeEvent).where(DischargeEvent.admission_id == ctx.admission.id).order_by(DischargeEvent.created_at)).all()
    assert [(item.previous_state, item.state) for item in events][0] == ("IN_TREATMENT", "CLINICALLY_READY")
    assert (events[-1].previous_state, events[-1].state) == ("CLINICALLY_READY", "DISCHARGED")
    ctx.generator.close()
