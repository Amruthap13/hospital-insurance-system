import uuid
from datetime import date, datetime, timezone

from app.auth import hash_password, issue_access_token
from app.db.models import Admission, AdmissionStatus, Document, DocumentStatus, InsuranceApplication, InsurancePackage, InsuranceProvider, InsuranceScheme, Patient, PolicyVersion, User, UserRole
from app.services.document_processing import _classify, _extract, _ocr


def _headers(db, user):
    token, _ = issue_access_token(db, user)
    return {"Authorization": f"Bearer {token}"}


def test_document_classification_is_uncertain_without_supported_signals():
    assert _classify("unrecognized content", "scan.bin") == ("UNKNOWN", 0)


def test_structured_extraction_separates_missing_and_extracted_fields():
    fields, missing, uncertain = _extract("Policy number: ABC-123\nProvider: Example Health\nBill amount: $120.50")
    assert fields["policy_number"] == "ABC-123"
    assert fields["provider_name"] == "Example Health"
    assert fields["bill_amount"] == "120.50"
    assert "patient_name" in missing
    assert "policy_number" not in uncertain


def test_patient_name_is_not_taken_from_another_party_name_label():
    """Phase 10 evaluation: on bills, "Hospital Name: ..." was extracted as the patient's name."""
    bill = "HOSPITAL BILL\nHospital Name: CareBridge General Hospital\nPatient Name: Asha Rao\nBill Amount: 500"
    assert _extract(bill)[0]["patient_name"] == "Asha Rao"
    assert _extract("Hospital Name: CareBridge General Hospital\nProvider Name: Synthetic Mutual")[0].get("patient_name") is None
    assert _extract("IDENTITY CARD\nName: Daniel Okafor")[0]["patient_name"] == "Daniel Okafor"
    assert _extract("Surname: Okafor")[0].get("patient_name") is None


def test_text_pdf_ocr_path_uses_real_pdf_processing(tmp_path):
    import fitz
    path = tmp_path / "policy.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Policy number: ABC-123")
    pdf.save(path)
    pdf.close()
    assert "ABC-123" in _ocr(path, "application/pdf")


def test_patient_upload_validates_signature_duplicate_and_isolation(client, monkeypatch):
    from app.db.session import get_db
    generator = client.app.dependency_overrides[get_db]()
    db = next(generator)
    patient_user = User(email="documents-patient@example.com", password_hash=hash_password("correct-password"), role=UserRole.PATIENT, first_name="Doc", last_name="Patient", is_active=True)
    other_user = User(email="documents-other@example.com", password_hash=hash_password("correct-password"), role=UserRole.PATIENT, first_name="Other", last_name="Patient", is_active=True)
    admin_user = User(email="documents-admin@example.com", password_hash=hash_password("correct-password"), role=UserRole.ADMIN, first_name="Doc", last_name="Admin", is_active=True)
    patient = Patient(user=patient_user, medical_record_number="MRN-DOC-1", date_of_birth=date(1990, 1, 1))
    other = Patient(user=other_user, medical_record_number="MRN-DOC-2", date_of_birth=date(1990, 1, 1))
    provider = InsuranceProvider(name="Doc Provider", code="DOC-PROVIDER")
    scheme = InsuranceScheme(provider=provider, name="Doc Scheme", code="DOC-SCHEME")
    package = InsurancePackage(scheme=scheme, name="Doc Package", code="DOC-PACKAGE", coverage_limit=1000)
    policy = PolicyVersion(package=package, version_number=1, effective_from=date(2020, 1, 1))
    admission = Admission(patient=patient, status=AdmissionStatus.ADMITTED, reason="Observation", admitted_at=datetime.now(timezone.utc))
    db.add_all([patient_user, other_user, admin_user, patient, other, provider, scheme, package, policy, admission]); db.flush()
    application = InsuranceApplication(patient_id=patient.id, admission_id=admission.id, package_id=package.id, policy_version_id=policy.id, requested_amount=100)
    db.add(application); db.commit(); db.refresh(application)
    patient_headers = _headers(db, patient_user)
    invalid = client.post(f"/api/v1/documents/patient/applications/{application.id}", files={"file": ("card.pdf", b"not a pdf", "application/pdf")}, data={"document_type": "INSURANCE_CARD"}, headers=patient_headers)
    assert invalid.status_code == 415
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "document_max_upload_bytes", 64)
    oversized = client.post(f"/api/v1/documents/patient/applications/{application.id}", files={"file": ("big.pdf", b"%PDF-1.7 " + b"0" * 100, "application/pdf")}, data={"document_type": "INSURANCE_CARD"}, headers=patient_headers)
    assert oversized.status_code == 413
    monkeypatch.undo()
    valid_bytes = b"%PDF-1.7\nsynthetic test document"
    uploaded = client.post(f"/api/v1/documents/patient/applications/{application.id}", files={"file": ("card.pdf", valid_bytes, "application/pdf")}, data={"document_type": "INSURANCE_CARD"}, headers=patient_headers)
    assert uploaded.status_code == 201
    document_id = uploaded.json()["id"]
    duplicate = client.post(f"/api/v1/documents/patient/applications/{application.id}", files={"file": ("copy.pdf", valid_bytes, "application/pdf")}, data={"document_type": "INSURANCE_CARD"}, headers=patient_headers)
    assert duplicate.status_code == 409
    assert client.get(f"/api/v1/documents/{document_id}", headers=_headers(db, other_user)).status_code == 403
    reviewed = client.patch(f"/api/v1/documents/{document_id}/review", json={"status": DocumentStatus.RESUBMISSION_REQUIRED, "reason": "Unreadable scan"}, headers=_headers(db, admin_user))
    assert reviewed.status_code == 200
    resubmitted = client.post(f"/api/v1/documents/patient/applications/{application.id}", files={"file": ("replacement.pdf", b"%PDF-1.7\ncorrected document", "application/pdf")}, data={"document_type": "INSURANCE_CARD", "resubmission_of_id": document_id}, headers=patient_headers)
    assert resubmitted.status_code == 201
    assert resubmitted.json()["resubmission_of_id"] == document_id
    generator.close()


def test_upload_order_survives_the_clock_stepping_back(client, monkeypatch):
    """Phase 10 e2e: a clock correction stamped a corrected bill before the bill it replaced, so the insurer
    kept evaluating (and asking about) the old one. Uploads to one application are now strictly ordered."""
    from datetime import timedelta

    from app.api import documents as documents_api
    from app.db.session import get_db
    from app.services.simulated_insurer import verified_documents_by_type

    generator = client.app.dependency_overrides[get_db]()
    db = next(generator)
    user = User(email="clock-patient@example.com", password_hash=hash_password("correct-password"), role=UserRole.PATIENT, first_name="Clock", last_name="Patient", is_active=True)
    patient = Patient(user=user, medical_record_number="MRN-CLOCK-1", date_of_birth=date(1990, 1, 1))
    provider = InsuranceProvider(name="Clock Provider", code="CLOCK-PROVIDER")
    scheme = InsuranceScheme(provider=provider, name="Clock Scheme", code="CLOCK-SCHEME")
    package = InsurancePackage(scheme=scheme, name="Clock Package", code="CLOCK-PACKAGE", coverage_limit=1000)
    policy = PolicyVersion(package=package, version_number=1, effective_from=date(2020, 1, 1))
    admission = Admission(patient=patient, status=AdmissionStatus.ADMITTED, reason="Observation", admitted_at=datetime.now(timezone.utc))
    db.add_all([user, patient, provider, scheme, package, policy, admission]); db.flush()
    application = InsuranceApplication(patient_id=patient.id, admission_id=admission.id, package_id=package.id, policy_version_id=policy.id, requested_amount=100)
    db.add(application); db.commit()
    headers = _headers(db, user)

    def upload(content):
        response = client.post(f"/api/v1/documents/patient/applications/{application.id}", files={"file": ("bill.pdf", content, "application/pdf")}, data={"document_type": "HOSPITAL_BILL"}, headers=headers)
        assert response.status_code == 201
        return db.get(Document, uuid.UUID(response.json()["id"]))

    first = upload(b"%PDF-1.7\nfirst bill")
    real_now = documents_api.utcnow()
    monkeypatch.setattr(documents_api, "utcnow", lambda: real_now - timedelta(seconds=8))  # the clock steps back 8 s
    second = upload(b"%PDF-1.7\ncorrected bill")
    assert second.uploaded_at > first.uploaded_at
    for document in (first, second):
        document.status = DocumentStatus.VERIFIED
    db.commit(); db.refresh(application)
    assert verified_documents_by_type(application)["hospital_bill"].id == second.id
    generator.close()
