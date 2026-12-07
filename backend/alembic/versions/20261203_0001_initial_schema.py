"""Create the initial clinical, insurance, audit, and authentication schema.

Revision ID: 20261203_0001
Revises:

This migration creates the schema *as it was at revision 0001*. It is derived from the
current SQLAlchemy models with everything that later migrations add (tables, columns,
and the constraints/indexes on those columns) removed, so that ``alembic upgrade head``
works on a fresh database and every later migration applies exactly once.

When a future migration adds a table or column, register it in ``LATER_TABLES`` or
``LATER_COLUMNS`` below. ``tests/test_migrations.py`` fails if this baseline and the
migration chain ever drift from the models.

Databases that already passed this revision are unaffected: Alembic never re-runs it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.base import Base
from app.db import models  # noqa: F401 - register all mapped tables

revision = "20261203_0001"
down_revision = None
branch_labels = None
depends_on = None

# Tables created by later revisions.
LATER_TABLES = frozenset({
    "insurance_application_history",                        # 0006
    "document_status_history", "document_ocr",               # 0007
    "document_classifications", "document_extractions",      # 0007
    "document_processing_jobs",                              # 0009
    "knowledge_chunks",                                      # 0010
    "agent_conversations", "agent_conversation_messages",    # 0011
    "agent_runs", "agent_actions",                           # 0011 (+0012 columns)
    "simulated_insurers", "insurer_submissions",             # 0014
    "insurer_decisions",                                     # 0014
    "clinical_notes", "discharge_policies",                  # 0015
    "billing_statements", "patient_payments",                # 0015
    "discharge_events",                                      # 0015
})

# Columns added to baseline tables by later revisions.
LATER_COLUMNS = {
    "treatment_status_history": {"previous_status"},                                                  # 0004
    "insurance_providers": {"contact_phone", "contact_address", "is_active"},                          # 0005
    "insurance_schemes": {"eligibility_conditions", "applicable_policies", "is_active"},              # 0005
    "insurance_packages": {"benefits", "exclusions", "applicable_conditions", "is_active",            # 0005
                           "waiting_period_days", "is_simulated"},                                    # 0006
    "policy_versions": {"policy_details"},                                                            # 0005
    "insurance_applications": {"admission_id", "requested_amount"},                                   # 0005, 0006
    "documents": {"file_size", "content_hash", "document_type", "resubmission_of_id"},                # 0007, 0008
    "discharges": {"reference_number", "discharged_by_user_id", "final_diagnosis", "treatment_summary",  # 0015
                   "discharge_recommendations", "discharge_instructions", "summary_document_id",
                   "insurance_application_id", "insurance_decision_id", "insurance_decision_reference",
                   "insurance", "billing", "validation", "administrative_notes", "created_at"},
}

# Column definitions that later revisions alter, as they were at baseline.
BASELINE_COLUMN_TYPES = {("documents", "status"): sa.String(length=20)}                               # 0007 widens to 30

BASELINE_EXPLICIT_INDEXES = frozenset({"ix_assignments_patient_active"})


def baseline_metadata() -> sa.MetaData:
    metadata = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name in LATER_TABLES:
            continue
        removed = LATER_COLUMNS.get(table.name, set())
        columns = []
        for column in table.columns:
            if column.name in removed:
                continue
            copy = column._copy()
            if (table.name, column.name) in BASELINE_COLUMN_TYPES:
                copy.type = BASELINE_COLUMN_TYPES[(table.name, column.name)]
            columns.append(copy)
        constraints: list[sa.Constraint] = [sa.UniqueConstraint(*constraint.columns.keys(), name=constraint.name)
                                            for constraint in table.constraints
                                            if isinstance(constraint, sa.UniqueConstraint) and len(constraint.columns) > 1 and not set(constraint.columns.keys()) & removed]
        # Column._copy() does not carry table-level foreign keys; copy them explicitly.
        for fk in table.foreign_key_constraints:
            if set(fk.column_keys) & removed or fk.referred_table.name in LATER_TABLES:
                continue
            constraints.append(sa.ForeignKeyConstraint(fk.column_keys, [element.target_fullname for element in fk.elements], name=fk.name, ondelete=fk.ondelete, onupdate=fk.onupdate))
        new_table = sa.Table(table.name, metadata, *columns, *constraints)
        for index in table.indexes:
            # Column-level index=True/unique indexes are recreated by Column._copy().
            if index.name in BASELINE_EXPLICIT_INDEXES:
                sa.Index(index.name, *[new_table.c[column.name] for column in index.columns], unique=index.unique)
    return metadata


def upgrade() -> None:
    baseline_metadata().create_all(bind=op.get_bind())


def downgrade() -> None:
    baseline_metadata().drop_all(bind=op.get_bind())
