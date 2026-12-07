"""Replace the legacy assignment uniqueness rule with an active-only rule.

Revision ID: 20261203_0003
Revises: 20261203_0002
"""

from alembic import op

revision = "20261203_0003"
down_revision = "20261203_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The initial migration may have created this name as a table-level unique
    # constraint. IF EXISTS makes this safe for fresh databases where the
    # corrected model metadata already created the partial index.
    op.execute(
        "ALTER TABLE doctor_patient_assignments "
        "DROP CONSTRAINT IF EXISTS uq_active_doctor_patient_assignment"
    )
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
