"""Align the database schema exactly with the SQLAlchemy models.

Revision ID: 20261205_0013
Revises: 20261205_0012

Fixes drift introduced by earlier revisions, for both existing and fresh databases.
Every step is guarded so it is safe whatever state a database is in:

* create foreign-key indexes the models declare but no migration created;
* backfill NULLs and enforce NOT NULL on JSON configuration columns that revision 0005
  added as nullable (the models require them);
* widen ``treatments.status`` / ``treatment_status_history.status`` to VARCHAR(30) on
  databases created before the models widened them (never narrowed on downgrade);
* drop duplicate uniqueness objects created alongside an equivalent one by revisions
  0007 and 0009 (a unique index next to a unique constraint on the same column).

No row is deleted. NULL JSON values are replaced with the model's empty default.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "20261205_0013"
down_revision: str | None = "20261205_0012"
branch_labels = None
depends_on = None

MISSING_FK_INDEXES = {
    "ix_doctor_patient_assignments_patient_id": ("doctor_patient_assignments", "patient_id"),
    "ix_document_status_history_changed_by_user_id": ("document_status_history", "changed_by_user_id"),
    "ix_insurance_application_history_changed_by_user_id": ("insurance_application_history", "changed_by_user_id"),
}

JSON_NOT_NULL = {
    ("insurance_schemes", "eligibility_conditions"): "{}",
    ("insurance_packages", "benefits"): "[]",
    ("insurance_packages", "exclusions"): "[]",
    ("insurance_packages", "applicable_conditions"): "{}",
    ("policy_versions", "policy_details"): "{}",
}

# Unique indexes duplicating the column's unique constraint (revision 0007).
DUPLICATE_UNIQUE_INDEXES = {
    "ix_document_ocr_document_id": "document_ocr",
    "ix_document_classifications_document_id": "document_classifications",
    "ix_document_extractions_document_id": "document_extractions",
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for name, (table, column) in MISSING_FK_INDEXES.items():
        op.create_index(name, table, [column], if_not_exists=True)

    for (table, column), empty in JSON_NOT_NULL.items():
        op.execute(sa.text(f"UPDATE {table} SET {column} = CAST(:empty AS JSON) WHERE {column} IS NULL").bindparams(empty=empty))
        op.alter_column(table, column, existing_type=sa.JSON(), nullable=False)

    # Databases created before treatment statuses were widened still use VARCHAR(20).
    # Widening is lossless and a no-op where the column is already VARCHAR(30).
    for table in ("treatments", "treatment_status_history"):
        op.alter_column(table, "status", type_=sa.String(length=30), existing_nullable=False)

    for name, table in DUPLICATE_UNIQUE_INDEXES.items():
        constraint_columns = [set(item["column_names"]) for item in inspector.get_unique_constraints(table)]
        if {"document_id"} in constraint_columns:  # only drop the index when the constraint still enforces uniqueness
            op.drop_index(name, table_name=table, if_exists=True)

    # Revision 0009 created both a unique constraint and a unique index on document_id.
    # The model declares the unique index, so the duplicate constraint is removed.
    unique_indexes = [index for index in inspector.get_indexes("document_processing_jobs") if index["unique"] and index["column_names"] == ["document_id"]]
    if unique_indexes:
        for constraint in inspector.get_unique_constraints("document_processing_jobs"):
            if constraint["column_names"] == ["document_id"] and constraint["name"]:
                op.drop_constraint(constraint["name"], "document_processing_jobs", type_="unique")


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not any(item["column_names"] == ["document_id"] for item in inspector.get_unique_constraints("document_processing_jobs")):
        op.create_unique_constraint("document_processing_jobs_document_id_key", "document_processing_jobs", ["document_id"])
    for name, table in DUPLICATE_UNIQUE_INDEXES.items():
        op.create_index(name, table, ["document_id"], unique=True, if_not_exists=True)
    for (table, column) in JSON_NOT_NULL:
        op.alter_column(table, column, existing_type=sa.JSON(), nullable=True)
    for name, (table, _) in MISSING_FK_INDEXES.items():
        op.drop_index(name, table_name=table, if_exists=True)
