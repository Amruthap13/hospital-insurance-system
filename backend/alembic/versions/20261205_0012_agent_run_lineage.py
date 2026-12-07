"""Link agent runs to conversations and resumed runs, and persist workflow results.

Revision ID: 20261205_0012
Revises: 20261205_0011

Additive only: three nullable columns on agent_runs. Existing rows are untouched.
Each step is guarded so the migration is safe on databases where the metadata-driven
initial migration already created these columns.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "20261205_0012"
down_revision: str | None = "20261205_0011"
branch_labels = None
depends_on = None

_COLUMNS = {
    "conversation_id": ("agent_conversations", "fk_agent_runs_conversation_id"),
    "parent_run_id": ("agent_runs", "fk_agent_runs_parent_run_id"),
}


def _existing_columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("agent_runs")}


def _existing_indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("agent_runs")}


def upgrade() -> None:
    columns = _existing_columns()
    for column, (target, constraint) in _COLUMNS.items():
        if column not in columns:
            op.add_column("agent_runs", sa.Column(column, sa.Uuid(), nullable=True))
            op.create_foreign_key(constraint, "agent_runs", target, [column], ["id"], ondelete="SET NULL")
        if f"ix_agent_runs_{column}" not in _existing_indexes():
            op.create_index(f"ix_agent_runs_{column}", "agent_runs", [column])
    if "result" not in columns:
        op.add_column("agent_runs", sa.Column("result", sa.JSON(), nullable=True))


def downgrade() -> None:
    columns = _existing_columns()
    if "result" in columns:
        op.drop_column("agent_runs", "result")
    foreign_keys = {fk["name"]: fk["constrained_columns"] for fk in sa.inspect(op.get_bind()).get_foreign_keys("agent_runs")}
    for column in _COLUMNS:
        if column in columns:
            op.drop_index(f"ix_agent_runs_{column}", table_name="agent_runs", if_exists=True)
            for name, constrained in foreign_keys.items():
                if name and constrained == [column]:
                    op.drop_constraint(name, "agent_runs", type_="foreignkey")
            op.drop_column("agent_runs", column)
