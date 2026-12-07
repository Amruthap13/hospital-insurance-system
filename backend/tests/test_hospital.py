from datetime import date

from app.auth import hash_password, issue_access_token
from app.db.models import Doctor, Patient, User, UserRole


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


def test_admin_can_search_update_and_toggle_patient(client):
    db, generator = _db(client)
    admin = _user(db, "hospital-admin@example.com", UserRole.ADMIN)
    patient_user = _user(db, "managed@example.com", UserRole.PATIENT)
    patient = Patient(user=patient_user, medical_record_number="MRN-MANAGED", date_of_birth=date(1990, 1, 1))
    db.add(patient); db.commit(); db.refresh(patient)
    headers = _headers(db, admin)
    assert client.get("/api/v1/admin/patients?search=MRN-MANAGED", headers=headers).json()[0]["id"] == str(patient.id)
    updated = client.patch(f"/api/v1/admin/patients/{patient.id}", json={"phone": "555-0100"}, headers=headers)
    assert updated.status_code == 200 and updated.json()["phone"] == "555-0100"
    disabled = client.patch(f"/api/v1/admin/patients/{patient.id}/account", json={"is_active": False}, headers=headers)
    assert disabled.status_code == 200 and disabled.json()["is_active"] is False
    generator.close()


def test_doctor_assignment_is_required_for_clinical_access(client):
    db, generator = _db(client)
    admin = _user(db, "assign-admin@example.com", UserRole.ADMIN)
    doctor_user = _user(db, "assigned@example.com", UserRole.DOCTOR)
    patient_user = _user(db, "assigned-patient@example.com", UserRole.PATIENT)
    other_user = _user(db, "other-patient@example.com", UserRole.PATIENT)
    doctor = Doctor(user=doctor_user, license_number="LIC-ASSIGN")
    patient = Patient(user=patient_user, medical_record_number="MRN-ASSIGN", date_of_birth=date(1990, 1, 1))
    other = Patient(user=other_user, medical_record_number="MRN-OTHER", date_of_birth=date(1991, 1, 1))
    db.add_all([doctor, patient, other]); db.commit(); db.refresh(doctor); db.refresh(patient); db.refresh(other)
    admin_headers = _headers(db, admin); doctor_headers = _headers(db, doctor_user); patient_headers = _headers(db, patient_user)
    assert client.get(f"/api/v1/doctor/patients/{patient.id}/admissions", headers=doctor_headers).status_code == 403
    assignment = client.post("/api/v1/admin/assignments", json={"doctor_id": str(doctor.id), "patient_id": str(patient.id)}, headers=admin_headers)
    assert assignment.status_code == 201
    assert client.get("/api/v1/doctor/patients", headers=doctor_headers).json()[0]["id"] == str(patient.id)
    assert client.get(f"/api/v1/clinical/patients/{other.id}/treatments", headers=doctor_headers).status_code == 403
    assert client.get(f"/api/v1/clinical/patients/{other.id}/treatments", headers=patient_headers).status_code == 403
    generator.close()


def test_treatment_status_history_and_patient_visibility(client):
    db, generator = _db(client)
    admin = _user(db, "treatment-admin@example.com", UserRole.ADMIN)
    doctor_user = _user(db, "treatment-doctor@example.com", UserRole.DOCTOR)
    patient_user = _user(db, "treatment-patient@example.com", UserRole.PATIENT)
    doctor = Doctor(user=doctor_user, license_number="LIC-TREATMENT")
    patient = Patient(user=patient_user, medical_record_number="MRN-TREATMENT", date_of_birth=date(1990, 1, 1))
    db.add_all([doctor, patient]); db.commit(); db.refresh(doctor); db.refresh(patient)
    admin_headers = _headers(db, admin); doctor_headers = _headers(db, doctor_user); patient_headers = _headers(db, patient_user)
    assert client.post("/api/v1/admin/assignments", json={"doctor_id": str(doctor.id), "patient_id": str(patient.id)}, headers=admin_headers).status_code == 201
    created = client.post(f"/api/v1/doctor/patients/{patient.id}/treatments", json={"diagnosis": "Recovery", "treatment_plan": "Observe and review"}, headers=doctor_headers)
    assert created.status_code == 201
    treatment_id = created.json()["id"]
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}/status", json={"status": "TREATMENT_ONGOING", "notes": "Started treatment"}, headers=doctor_headers).status_code == 200
    visible = client.get("/api/v1/patient/me/treatments", headers=patient_headers)
    assert visible.status_code == 200
    assert visible.json()[0]["status"] == "TREATMENT_ONGOING"
    assert visible.json()[0]["status_history"][-1]["previous_status"] == "ADMITTED"
    assert client.patch(f"/api/v1/doctor/treatments/{treatment_id}/status", json={"status": "DISCHARGED"}, headers=doctor_headers).status_code == 400
    assert client.get("/api/v1/patient/me/notifications", headers=patient_headers).json()
    generator.close()


def test_admin_registration_and_admission_are_real_api_workflows(client):
    db, generator = _db(client)
    admin = _user(db, "workflow-admin@example.com", UserRole.ADMIN)
    patient_user = _user(db, "workflow-patient@example.com", UserRole.PATIENT)
    patient = Patient(user=patient_user, medical_record_number="MRN-WORKFLOW", date_of_birth=date(1990, 1, 1))
    db.add(patient); db.commit(); db.refresh(patient)
    headers = _headers(db, admin)
    doctor = client.post("/api/v1/admin/doctors", json={"email": "new-doctor@example.com", "first_name": "New", "last_name": "Doctor", "license_number": "LIC-NEW"}, headers=headers)
    assert doctor.status_code == 201
    admission = client.post("/api/v1/admin/admissions", json={"patient_id": str(patient.id), "admitting_doctor_id": doctor.json()["id"], "reason": "Observation"}, headers=headers)
    assert admission.status_code == 201
    patient_headers = _headers(db, patient_user)
    own_admissions = client.get("/api/v1/patient/me/admissions", headers=patient_headers)
    assert own_admissions.status_code == 200 and own_admissions.json()[0]["reason"] == "Observation"
    duplicate = client.post("/api/v1/admin/doctors", json={"email": "new-doctor@example.com", "first_name": "Duplicate", "last_name": "Doctor", "license_number": "LIC-NEW-2"}, headers=headers)
    assert duplicate.status_code == 409
    generator.close()


def test_doctor_upload_rejects_unpermitted_file_type(client):
    db, generator = _db(client)
    admin = _user(db, "upload-admin@example.com", UserRole.ADMIN)
    doctor_user = _user(db, "upload-doctor@example.com", UserRole.DOCTOR)
    patient_user = _user(db, "upload-patient@example.com", UserRole.PATIENT)
    doctor = Doctor(user=doctor_user, license_number="LIC-UPLOAD")
    patient = Patient(user=patient_user, medical_record_number="MRN-UPLOAD", date_of_birth=date(1990, 1, 1))
    db.add_all([doctor, patient]); db.commit(); db.refresh(doctor); db.refresh(patient)
    admin_headers = _headers(db, admin); doctor_headers = _headers(db, doctor_user)
    assert client.post("/api/v1/admin/assignments", json={"doctor_id": str(doctor.id), "patient_id": str(patient.id)}, headers=admin_headers).status_code == 201
    response = client.post(f"/api/v1/doctor/patients/{patient.id}/documents", files={"file": ("record.txt", b"not medical", "text/plain")}, headers=doctor_headers)
    assert response.status_code == 415
    generator.close()
