from datetime import date
from datetime import datetime, timedelta, timezone

import jwt

from app.auth import hash_password, issue_access_token
from app.db.models import Admission, AuditLog, Doctor, DoctorPatientAssignment, Patient, User, UserRole
from app.core.config import get_settings


def create_user(client, email: str, role: UserRole, active: bool = True):
    from app.db.session import get_db
    session_generator = client.app.dependency_overrides[get_db]()
    db = next(session_generator)
    user = User(email=email, password_hash=hash_password("correct-password"), role=role, first_name="Test", last_name="User", is_active=active)
    db.add(user)
    db.commit()
    db.refresh(user)
    return db, user, session_generator


def auth_header(client, db, user):
    token, _ = issue_access_token(db, user)
    return {"Authorization": f"Bearer {token}"}


def test_successful_login(client):
    db, user, generator = create_user(client, "active@example.com", UserRole.ADMIN)
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": "correct-password"})
    generator.close()
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"


def test_patient_can_sign_in_with_hospital_patient_id(client):
    db, user, generator = create_user(client, "patient-login@example.com", UserRole.PATIENT)
    db.add(Patient(user_id=user.id, medical_record_number="HSP-20481", date_of_birth=date(1990, 1, 1)))
    db.commit()
    response = client.post("/api/v1/auth/login", json={"patient_id": "HSP-20481", "password": "correct-password", "portal": "PATIENT"})
    generator.close()
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "PATIENT"


def test_staff_registration_generates_patient_id_and_patient_can_use_it(client):
    db, admin, generator = create_user(client, "patient-id-admin@example.com", UserRole.ADMIN)
    created = client.post("/api/v1/patients", json={
        "email": "generated-patient@example.com",
        "first_name": "Generated",
        "last_name": "Patient",
        "date_of_birth": "1990-01-01",
    }, headers=auth_header(client, db, admin))
    assert created.status_code == 201
    patient_id = created.json()["medical_record_number"]
    assert patient_id.startswith("HSP-")
    assert client.post("/api/v1/auth/activate", json={"token": created.json()["activation_token"], "password": "new-password"}).status_code == 200
    login = client.post("/api/v1/auth/login", json={"patient_id": patient_id, "password": "new-password", "portal": "PATIENT"})
    generator.close()
    assert login.status_code == 200
    assert login.json()["user"]["role"] == "PATIENT"


def test_portal_login_type_is_enforced_server_side(client):
    db, patient, generator = create_user(client, "patient-role@example.com", UserRole.PATIENT)
    db.add(Patient(user_id=patient.id, medical_record_number="HSP-20482", date_of_birth=date(1990, 1, 1)))
    db.commit()
    response = client.post("/api/v1/auth/login", json={"email": patient.email, "password": "correct-password", "portal": "STAFF"})
    generator.close()
    assert response.status_code == 401


def test_admin_dashboard_is_live_and_admin_only(client):
    db, admin, generator = create_user(client, "dashboard-admin@example.com", UserRole.ADMIN)
    patient_user = User(email="dashboard-patient@example.com", password_hash=hash_password("correct-password"), role=UserRole.PATIENT, first_name="Recent", last_name="Patient", is_active=True)
    patient = Patient(user=patient_user, medical_record_number="HSP-20483", date_of_birth=date(1990, 1, 1))
    db.add(patient)
    db.commit()
    db.add(Admission(patient_id=patient.id, reason="Dashboard test admission"))
    db.commit()
    headers = auth_header(client, db, admin)
    response = client.get("/api/v1/admin/dashboard", headers=headers)
    generator.close()
    assert response.status_code == 200
    assert response.json()["total_patients"] == 1
    assert response.json()["active_patients"] == 1
    assert response.json()["patients_awaiting_discharge"] == 0
    assert response.json()["recent_patients"][0]["medical_record_number"] == "HSP-20483"
    assert client.get("/api/v1/admin/dashboard").status_code == 401
    patient_token, _ = issue_access_token(db, patient_user)
    assert client.get("/api/v1/admin/dashboard", headers={"Authorization": f"Bearer {patient_token}"}).status_code == 403


def test_audit_log_review_is_admin_only_and_filterable(client):
    db, admin, generator = create_user(client, "audit-viewer@example.com", UserRole.ADMIN)
    db.add(AuditLog(actor_user_id=admin.id, action="patient_registered", entity_type="Patient", details={"source": "test"}))
    db.commit()
    admin_headers = auth_header(client, db, admin)
    response = client.get("/api/v1/admin/audit-logs?action=patient_registered", headers=admin_headers)
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["action"] == "patient_registered"
    assert client.get("/api/v1/admin/audit-logs").status_code == 401
    patient_user = User(email="audit-patient@example.com", password_hash=hash_password("correct-password"), role=UserRole.PATIENT, first_name="Audit", last_name="Patient", is_active=True)
    db.add(patient_user)
    db.commit()
    patient_token, _ = issue_access_token(db, patient_user)
    generator.close()
    assert client.get("/api/v1/admin/audit-logs", headers={"Authorization": f"Bearer {patient_token}"}).status_code == 403


def test_invalid_password(client):
    db, user, generator = create_user(client, "wrong@example.com", UserRole.ADMIN)
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": "wrong-password"})
    generator.close()
    assert response.status_code == 401


def test_inactive_account(client):
    db, user, generator = create_user(client, "inactive@example.com", UserRole.PATIENT, active=False)
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": "correct-password"})
    generator.close()
    assert response.status_code == 403


def test_unauthorized_access(client):
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401


def test_role_restrictions(client):
    db, user, generator = create_user(client, "patient@example.com", UserRole.PATIENT)
    response = client.post("/api/v1/patients", json={"email": "new@example.com", "first_name": "New", "last_name": "Patient", "date_of_birth": "1990-01-01", "medical_record_number": "MRN-1"}, headers=auth_header(client, db, user))
    generator.close()
    assert response.status_code == 403


def test_patient_data_isolation(client):
    db, user, generator = create_user(client, "patient2@example.com", UserRole.PATIENT)
    patient = Patient(user_id=user.id, medical_record_number="MRN-2", date_of_birth=date(1990, 1, 1))
    db.add(patient)
    db.commit()
    db.refresh(patient)
    response = client.get(f"/api/v1/patients/{patient.id}", headers=auth_header(client, db, user))
    generator.close()
    assert response.status_code == 403


def test_logout_revokes_token(client):
    db, user, generator = create_user(client, "logout@example.com", UserRole.ADMIN)
    headers = auth_header(client, db, user)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    generator.close()


def test_password_change_revokes_existing_sessions(client):
    db, user, generator = create_user(client, "password@example.com", UserRole.ADMIN)
    old_token, _ = issue_access_token(db, user)
    response = client.post("/api/v1/auth/password", json={"current_password": "correct-password", "new_password": "new-password"}, headers={"Authorization": f"Bearer {old_token}"})
    assert response.status_code == 204
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": user.email, "password": "new-password"}).status_code == 200
    generator.close()


def test_activation_token_is_one_time_use(client):
    db, admin, generator = create_user(client, "staff-once@example.com", UserRole.ADMIN)
    response = client.post("/api/v1/patients", json={"email": "once@example.com", "first_name": "Once", "last_name": "Patient", "date_of_birth": "1990-01-01", "medical_record_number": "MRN-ONCE"}, headers=auth_header(client, db, admin))
    token = response.json()["activation_token"]
    assert client.post("/api/v1/auth/activate", json={"token": token, "password": "new-password"}).status_code == 200
    assert client.post("/api/v1/auth/activate", json={"token": token, "password": "another-password"}).status_code == 400
    generator.close()


def test_password_hash_is_argon2id(client):
    db, user, generator = create_user(client, "hash@example.com", UserRole.ADMIN)
    assert user.password_hash.startswith("$argon2id$")
    generator.close()


def test_doctor_assignment_restriction(client):
    from datetime import date
    from app.db.session import get_db
    generator = client.app.dependency_overrides[get_db]()
    db = next(generator)
    doctor_user = User(email="assigned-doctor@example.com", password_hash=hash_password("correct-password"), role=UserRole.DOCTOR, first_name="Assigned", last_name="Doctor", is_active=True)
    patient_user = User(email="assigned-patient@example.com", password_hash=hash_password("correct-password"), role=UserRole.PATIENT, first_name="Assigned", last_name="Patient", is_active=True)
    patient = Patient(user=patient_user, medical_record_number="MRN-DOCTOR", date_of_birth=date(1990, 1, 1))
    doctor = Doctor(user=doctor_user, license_number="LIC-DOCTOR")
    db.add_all([doctor, patient])
    db.commit()
    token, _ = issue_access_token(db, doctor_user)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/api/v1/patients/{patient.id}", headers=headers).status_code == 403
    db.add(DoctorPatientAssignment(doctor_id=doctor.id, patient_id=patient.id, assigned_by_user_id=doctor_user.id))
    db.commit()
    assert client.get(f"/api/v1/patients/{patient.id}", headers=headers).status_code == 200
    generator.close()


def test_security_and_admin_actions_are_audited(client):
    from app.db.session import get_db
    db, admin, generator = create_user(client, "audit-admin@example.com", UserRole.ADMIN)
    headers = auth_header(client, db, admin)
    client.post("/api/v1/patients", json={"email": "audit-patient@example.com", "first_name": "Audit", "last_name": "Patient", "date_of_birth": "1990-01-01", "medical_record_number": "MRN-AUDIT"}, headers=headers)
    client.post("/api/v1/auth/logout", headers=headers)
    events = db.query(AuditLog.action).filter(AuditLog.actor_user_id == admin.id).all()
    generator.close()
    actions = {action for (action,) in events}
    assert {"patient_account_created", "logout"}.issubset(actions)


def test_expired_and_bad_signature_tokens_are_rejected(client):
    expired = jwt.encode({"sub": "00000000-0000-0000-0000-000000000001", "jti": "expired", "exp": datetime.now(timezone.utc) - timedelta(minutes=1)}, get_settings().jwt_secret_key, algorithm="HS256")
    bad_signature = jwt.encode({"sub": "00000000-0000-0000-0000-000000000001", "jti": "bad", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}, "wrong-secret", algorithm="HS256")
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_signature}"}).status_code == 401


def test_staff_managed_patient_activation(client):
    db, admin, generator = create_user(client, "staff@example.com", UserRole.ADMIN)
    response = client.post(
        "/api/v1/patients",
        json={"email": "activated@example.com", "first_name": "Activated", "last_name": "Patient", "date_of_birth": "1990-01-01", "medical_record_number": "MRN-A"},
        headers=auth_header(client, db, admin),
    )
    assert response.status_code == 201
    activation_token = response.json()["activation_token"]
    activated = client.post("/api/v1/auth/activate", json={"token": activation_token, "password": "new-password"})
    assert activated.status_code == 200
    login = client.post("/api/v1/auth/login", json={"email": "activated@example.com", "password": "new-password"})
    generator.close()
    assert login.status_code == 200
