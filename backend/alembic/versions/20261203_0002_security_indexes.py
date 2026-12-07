"""Add FK indexes and enforce one active doctor assignment per patient pair.

Revision ID: 20261203_0002
Revises: 20261203_0001
"""

from alembic import op

revision = "20261203_0002"
down_revision = "20261203_0001"
branch_labels = None
depends_on = None


_indexes = {
    "ix_doctor_patient_assignments_doctor_id": ("doctor_patient_assignments", ["doctor_id"]),
    "ix_doctors_department_id": ("doctors", ["department_id"]),
    "ix_doctor_patient_assignments_assigned_by_user_id": ("doctor_patient_assignments", ["assigned_by_user_id"]),
    "ix_admissions_admitting_doctor_id": ("admissions", ["admitting_doctor_id"]),
    "ix_treatments_doctor_id": ("treatments", ["doctor_id"]),
    "ix_treatments_admission_id": ("treatments", ["admission_id"]),
    "ix_treatment_status_history_treatment_id": ("treatment_status_history", ["treatment_id"]),
    "ix_treatment_status_history_changed_by_user_id": ("treatment_status_history", ["changed_by_user_id"]),
    "ix_insurance_schemes_provider_id": ("insurance_schemes", ["provider_id"]),
    "ix_insurance_packages_scheme_id": ("insurance_packages", ["scheme_id"]),
    "ix_policy_versions_package_id": ("policy_versions", ["package_id"]),
    "ix_policy_rules_policy_version_id": ("policy_rules", ["policy_version_id"]),
    "ix_document_requirements_policy_version_id": ("document_requirements", ["policy_version_id"]),
    "ix_insurance_applications_package_id": ("insurance_applications", ["package_id"]),
    "ix_insurance_applications_policy_version_id": ("insurance_applications", ["policy_version_id"]),
    "ix_documents_application_id": ("documents", ["application_id"]),
    "ix_documents_document_requirement_id": ("documents", ["document_requirement_id"]),
    "ix_documents_uploaded_by_user_id": ("documents", ["uploaded_by_user_id"]),
    "ix_document_reviews_document_id": ("document_reviews", ["document_id"]),
    "ix_document_reviews_reviewer_id": ("document_reviews", ["reviewer_id"]),
    "ix_eligibility_checks_application_id": ("eligibility_checks", ["application_id"]),
    "ix_eligibility_checks_patient_id": ("eligibility_checks", ["patient_id"]),
    "ix_eligibility_checks_checked_by_user_id": ("eligibility_checks", ["checked_by_user_id"]),
    "ix_insurance_approvals_application_id": ("insurance_approvals", ["application_id"]),
    "ix_insurance_approvals_approved_by_user_id": ("insurance_approvals", ["approved_by_user_id"]),
    "ix_discharges_patient_id": ("discharges", ["patient_id"]),
    "ix_discharges_admission_id": ("discharges", ["admission_id"]),
    "ix_discharges_initiated_by_doctor_id": ("discharges", ["initiated_by_doctor_id"]),
    "ix_discharges_approved_by_user_id": ("discharges", ["approved_by_user_id"]),
    "ix_notifications_patient_id": ("notifications", ["patient_id"]),
    "ix_audit_logs_actor_user_id": ("audit_logs", ["actor_user_id"]),
}


def upgrade() -> None:
    for name, (table, columns) in _indexes.items():
        op.create_index(name, table, columns, if_not_exists=True)
    op.create_index(
        "uq_active_doctor_patient_assignment",
        "doctor_patient_assignments",
        ["doctor_id", "patient_id"],
        unique=True,
        postgresql_where="active = true",
        sqlite_where="active = 1",
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("uq_active_doctor_patient_assignment", table_name="doctor_patient_assignments", if_exists=True)
    for name, (table, _) in reversed(list(_indexes.items())):
        op.drop_index(name, table_name=table, if_exists=True)
