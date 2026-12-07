"""Phase 10: indexes for login throttling.

Revision ID: 20261205_0016
Revises: 20261205_0015

Login throttling counts recent ``login_failed`` audit entries per account and per client
address. These two composite indexes keep that lookup cheap as the audit log grows.
Purely additive: no data is changed.
"""

from __future__ import annotations

from alembic import op

revision = "20261205_0016"
down_revision = "20261205_0015"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_audit_logs_action_entity_created": ["action", "entity_id", "created_at"],
    "ix_audit_logs_action_ip_created": ["action", "ip_address", "created_at"],
}


def upgrade() -> None:
    for name, columns in INDEXES.items():
        op.create_index(name, "audit_logs", columns, if_not_exists=True)


def downgrade() -> None:
    for name in reversed(list(INDEXES)):
        op.drop_index(name, table_name="audit_logs", if_exists=True)
