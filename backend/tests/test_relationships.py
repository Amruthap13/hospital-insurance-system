from datetime import date

from app.db.models import Department, Doctor, DoctorPatientAssignment, Patient, User, UserRole


def test_database_relationships(client):
    from app.db.session import get_db
    generator = client.app.dependency_overrides[get_db]()
    db = next(generator)
    admin = User(email="admin@example.com", password_hash="hash", role=UserRole.ADMIN, first_name="A", last_name="D", is_active=True)
    doctor_user = User(email="doctor@example.com", password_hash="hash", role=UserRole.DOCTOR, first_name="D", last_name="O", is_active=True)
    patient_user = User(email="patient@example.com", password_hash="hash", role=UserRole.PATIENT, first_name="P", last_name="A", is_active=True)
    department = Department(name="Cardiology")
    doctor = Doctor(user=doctor_user, license_number="LIC-1", department=department)
    patient = Patient(user=patient_user, medical_record_number="MRN-1", date_of_birth=date(1990, 1, 1))
    db.add_all([admin, doctor_user, patient_user, department, doctor, patient])
    db.flush()
    assignment = DoctorPatientAssignment(doctor=doctor, patient=patient, assigned_by_user_id=admin.id)
    db.add(assignment)
    db.commit()
    assert doctor.department.name == "Cardiology"
    assert doctor.assignments[0].patient.medical_record_number == "MRN-1"
    generator.close()
