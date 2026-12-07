from datetime import date, datetime, timedelta, timezone

from app.auth import hash_password, issue_access_token
from app.db.models import Admission, AdmissionStatus, Patient, User, UserRole


def _user(db, email: str, role: UserRole) -> User:
    user = User(email=email, password_hash=hash_password("correct-password"), role=role, first_name=role.value.title(), last_name="Tester", is_active=True)
    db.add(user)
    db.flush()
    return user


def _headers(db, user: User) -> dict[str, str]:
    token, _ = issue_access_token(db, user)
    return {"Authorization": f"Bearer {token}"}


def _db(client):
    from app.db.session import get_db
    generator = client.app.dependency_overrides[get_db]()
    return next(generator), generator


def _patient(db, email: str, mrn: str, birth_date: date) -> tuple[User, Patient]:
    user = _user(db, email, UserRole.PATIENT)
    patient = Patient(user=user, medical_record_number=mrn, date_of_birth=birth_date)
    db.add(patient)
    db.commit()
    db.refresh(patient)
    return user, patient


def test_insurance_configuration_crud_and_association_validation(client):
    db, generator = _db(client)
    admin = _user(db, "insurance-admin@example.com", UserRole.ADMIN)
    headers = _headers(db, admin)
    provider = client.post("/api/v1/insurance/providers", json={"name": "Acme Health", "code": "ACME", "contact_email": "help@acme.example", "contact_phone": "+1-555-0100"}, headers=headers)
    assert provider.status_code == 201
    provider_id = provider.json()["id"]
    assert client.post("/api/v1/insurance/providers", json={"name": "Acme Health", "code": "ACME-2"}, headers=headers).status_code == 409
    assert client.post("/api/v1/insurance/schemes", json={"provider_id": "00000000-0000-0000-0000-000000000000", "name": "Invalid", "code": "INVALID-SCHEME"}, headers=headers).status_code == 404
    scheme = client.post("/api/v1/insurance/schemes", json={"provider_id": provider_id, "name": "Standard", "code": "ACME-STANDARD", "eligibility_conditions": {"min_age": 18}}, headers=headers)
    assert scheme.status_code == 201
    scheme_id = scheme.json()["id"]
    package = client.post("/api/v1/insurance/packages", json={"scheme_id": scheme_id, "name": "Inpatient", "code": "ACME-INPATIENT", "coverage_limit": 100000, "benefits": ["Hospitalization"], "exclusions": ["Cosmetic care"]}, headers=headers)
    assert package.status_code == 201
    assert package.json()["benefits"] == ["Hospitalization"]
    policy = client.post("/api/v1/insurance/policies", json={"package_id": package.json()["id"], "effective_from": "2020-01-01", "policy_details": {"title": "Standard 2020"}, "rules": [{"code": "AGE", "description": "Adult patients only", "rule_type": "MIN_AGE", "rule_value": {"value": 18}}], "document_requirements": [{"document_type": "IDENTITY", "required": True}]}, headers=headers)
    assert policy.status_code == 201
    assert policy.json()["version_number"] == 1
    assert len(policy.json()["document_requirements"]) == 1
    assert client.post("/api/v1/insurance/packages", json={"scheme_id": "00000000-0000-0000-0000-000000000000", "name": "Invalid", "code": "INVALID", "coverage_limit": 1}, headers=headers).status_code == 404
    generator.close()


def test_application_preserves_policy_version_and_patient_isolation(client):
    db, generator = _db(client)
    admin = _user(db, "application-admin@example.com", UserRole.ADMIN)
    patient_user, patient = _patient(db, "insurance-patient@example.com", "MRN-INSURANCE", date(1990, 1, 1))
    other_user, other_patient = _patient(db, "other-insurance-patient@example.com", "MRN-OTHER-INSURANCE", date(1990, 1, 1))
    admission = Admission(patient_id=patient.id, status=AdmissionStatus.ADMITTED, reason="Inpatient observation", admitted_at=datetime.now(timezone.utc))
    db.add(admission); db.commit(); db.refresh(admission)
    headers = _headers(db, admin)
    provider = client.post("/api/v1/insurance/providers", json={"name": "Secure Health", "code": "SECURE"}, headers=headers).json()
    scheme = client.post("/api/v1/insurance/schemes", json={"provider_id": provider["id"], "name": "Core", "code": "SECURE-CORE"}, headers=headers).json()
    package = client.post("/api/v1/insurance/packages", json={"scheme_id": scheme["id"], "name": "Core Inpatient", "code": "SECURE-CORE-IN", "coverage_limit": 50000}, headers=headers).json()
    policy = client.post("/api/v1/insurance/policies", json={"package_id": package["id"], "effective_from": "2020-01-01"}, headers=headers).json()
    patient_headers = _headers(db, patient_user)
    application = client.post("/api/v1/insurance/applications", json={"admission_id": str(admission.id), "package_id": package["id"], "policy_version_id": policy["id"], "requested_amount": 1000}, headers=patient_headers)
    assert application.status_code == 201
    application_id = application.json()["id"]
    assert application.json()["policy_version_number"] == 1
    assert client.get("/api/v1/insurance/patient/me", headers=patient_headers).json()[0]["id"] == application_id
    assert client.get(f"/api/v1/insurance/applications/{application_id}", headers=_headers(db, other_user)).status_code == 403
    assert client.get("/api/v1/insurance/applications", headers=patient_headers).status_code == 403
    second_policy = client.post("/api/v1/insurance/policies", json={"package_id": package["id"], "effective_from": "2030-01-01"}, headers=headers)
    assert second_policy.status_code == 201
    assert client.get(f"/api/v1/insurance/applications/{application_id}", headers=headers).json()["policy_version_number"] == 1
    assert client.post("/api/v1/insurance/applications", json={"patient_id": str(other_patient.id), "admission_id": str(admission.id), "package_id": package["id"], "policy_version_id": policy["id"], "requested_amount": 1000}, headers=headers).status_code == 400
    generator.close()


def test_deterministic_eligibility_boundary_and_role_permissions(client):
    db, generator = _db(client)
    admin = _user(db, "eligibility-admin@example.com", UserRole.ADMIN)
    patient_user, patient = _patient(db, "eligible-patient@example.com", "MRN-ELIGIBLE", date.today().replace(year=date.today().year - 18) + timedelta(days=1))
    admission = Admission(patient_id=patient.id, status=AdmissionStatus.ADMITTED, reason="Emergency admission", admitted_at=datetime.now(timezone.utc))
    db.add(admission); db.commit(); db.refresh(admission)
    admin_headers = _headers(db, admin)
    provider = client.post("/api/v1/insurance/providers", json={"name": "Rule Health", "code": "RULE"}, headers=admin_headers).json()
    scheme = client.post("/api/v1/insurance/schemes", json={"provider_id": provider["id"], "name": "Adult", "code": "RULE-ADULT", "eligibility_conditions": {"min_age": 18}}, headers=admin_headers).json()
    package = client.post("/api/v1/insurance/packages", json={"scheme_id": scheme["id"], "name": "Adult inpatient", "code": "RULE-ADULT-IN", "coverage_limit": 1}, headers=admin_headers).json()
    policy = client.post("/api/v1/insurance/policies", json={"package_id": package["id"], "effective_from": "2020-01-01", "rules": [{"code": "ADMIT", "description": "Active admission", "rule_type": "ADMISSION_REQUIRED", "rule_value": {"value": True}}]}, headers=admin_headers).json()
    patient_headers = _headers(db, patient_user)
    application = client.post("/api/v1/insurance/applications", json={"admission_id": str(admission.id), "package_id": package["id"], "policy_version_id": policy["id"], "requested_amount": 1}, headers=patient_headers).json()
    result = client.post(f"/api/v1/insurance/applications/{application['id']}/eligibility", headers=admin_headers)
    assert result.status_code == 200
    assert result.json()["status"] == "INELIGIBLE"
    assert any("below" in reason for reason in result.json()["details"]["reasons"])
    assert client.post(f"/api/v1/insurance/applications/{application['id']}/eligibility", headers=patient_headers).status_code == 403
    assert client.get("/api/v1/insurance/providers", headers=patient_headers).status_code == 403
    generator.close()
