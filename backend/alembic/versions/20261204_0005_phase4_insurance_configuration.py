"""Extend existing insurance tables for Phase 4 configuration and applications."""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20261204_0005"
down_revision: str | None = "20261204_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("insurance_providers", sa.Column("contact_phone", sa.String(length=40), nullable=True))
    op.add_column("insurance_providers", sa.Column("contact_address", sa.Text(), nullable=True))
    op.add_column("insurance_providers", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.alter_column("insurance_providers", "is_active", server_default=None)

    op.add_column("insurance_schemes", sa.Column("eligibility_conditions", sa.JSON(), nullable=True))
    op.add_column("insurance_schemes", sa.Column("applicable_policies", sa.Text(), nullable=True))
    op.add_column("insurance_schemes", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.alter_column("insurance_schemes", "eligibility_conditions", server_default=sa.text("'{}'"))
    op.alter_column("insurance_schemes", "is_active", server_default=None)

    op.add_column("insurance_packages", sa.Column("benefits", sa.JSON(), nullable=True))
    op.add_column("insurance_packages", sa.Column("exclusions", sa.JSON(), nullable=True))
    op.add_column("insurance_packages", sa.Column("applicable_conditions", sa.JSON(), nullable=True))
    op.add_column("insurance_packages", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.alter_column("insurance_packages", "is_active", server_default=None)

    op.add_column("policy_versions", sa.Column("policy_details", sa.JSON(), nullable=True))
    op.add_column("insurance_applications", sa.Column("admission_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_insurance_applications_admission_id",
        "insurance_applications",
        "admissions",
        ["admission_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_insurance_applications_admission_id", "insurance_applications", ["admission_id"])


def downgrade() -> None:
    op.drop_index("ix_insurance_applications_admission_id", table_name="insurance_applications")
    op.drop_constraint("fk_insurance_applications_admission_id", "insurance_applications", type_="foreignkey")
    op.drop_column("insurance_applications", "admission_id")
    op.drop_column("policy_versions", "policy_details")
    op.drop_column("insurance_packages", "is_active")
    op.drop_column("insurance_packages", "applicable_conditions")
    op.drop_column("insurance_packages", "exclusions")
    op.drop_column("insurance_packages", "benefits")
    op.drop_column("insurance_schemes", "is_active")
    op.drop_column("insurance_schemes", "applicable_policies")
    op.drop_column("insurance_schemes", "eligibility_conditions")
    op.drop_column("insurance_providers", "is_active")
    op.drop_column("insurance_providers", "contact_address")
    op.drop_column("insurance_providers", "contact_phone")
