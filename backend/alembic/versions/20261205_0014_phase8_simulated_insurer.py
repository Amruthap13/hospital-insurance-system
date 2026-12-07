"""Phase 8: simulated insurer configuration, submissions and append-only decisions.

Revision ID: 20261205_0014
Revises: 20261205_0013

Adds three tables:

* ``simulated_insurers`` - per-provider deterministic decision-engine configuration;
* ``insurer_submissions`` - immutable submissions with snapshotted inputs and rules;
* ``insurer_decisions`` - append-only insurer decisions.

On PostgreSQL, triggers reject UPDATE, DELETE and TRUNCATE on submissions and decisions,
so the history stays immutable even for raw SQL. Purely additive: existing data is untouched.
Downgrading drops the new tables and therefore their history.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "20261205_0014"
down_revision: str | None = "20261205_0013"
branch_labels = None
depends_on = None

IMMUTABLE_TABLES = ("insurer_submissions", "insurer_decisions")

IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION prevent_insurer_history_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not permitted', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table('simulated_insurers',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('provider_id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=50), nullable=False),
    sa.Column('name', sa.String(length=180), nullable=False),
    sa.Column('rules', sa.JSON(), nullable=False),
    sa.Column('rules_version', sa.Integer(), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['provider_id'], ['insurance_providers.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code'),
    sa.UniqueConstraint('provider_id')
    )
    op.create_table('insurer_submissions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('application_id', sa.Uuid(), nullable=False),
    sa.Column('insurer_id', sa.Uuid(), nullable=False),
    sa.Column('submission_number', sa.Integer(), nullable=False),
    sa.Column('previous_submission_id', sa.Uuid(), nullable=True),
    sa.Column('claim_reference', sa.String(length=60), nullable=False),
    sa.Column('submitted_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('policy_version_id', sa.Uuid(), nullable=False),
    sa.Column('eligibility_check_id', sa.Uuid(), nullable=False),
    sa.Column('requested_amount', sa.Integer(), nullable=False),
    sa.Column('inputs', sa.JSON(), nullable=False),
    sa.Column('rules_version', sa.Integer(), nullable=False),
    sa.Column('rules_snapshot', sa.JSON(), nullable=False),
    sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['application_id'], ['insurance_applications.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['eligibility_check_id'], ['eligibility_checks.id'], ),
    sa.ForeignKeyConstraint(['insurer_id'], ['simulated_insurers.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['policy_version_id'], ['policy_versions.id'], ),
    sa.ForeignKeyConstraint(['previous_submission_id'], ['insurer_submissions.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['submitted_by_user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('application_id', 'submission_number', name='uq_insurer_submission_number'),
    sa.UniqueConstraint('claim_reference')
    )
    op.create_index('ix_insurer_submissions_application_id', 'insurer_submissions', ['application_id'], unique=False)
    op.create_index('ix_insurer_submissions_eligibility_check_id', 'insurer_submissions', ['eligibility_check_id'], unique=False)
    op.create_index('ix_insurer_submissions_insurer_id', 'insurer_submissions', ['insurer_id'], unique=False)
    op.create_index('ix_insurer_submissions_policy_version_id', 'insurer_submissions', ['policy_version_id'], unique=False)
    op.create_index('ix_insurer_submissions_previous_submission_id', 'insurer_submissions', ['previous_submission_id'], unique=False)
    op.create_index('ix_insurer_submissions_submitted_by_user_id', 'insurer_submissions', ['submitted_by_user_id'], unique=False)
    op.create_table('insurer_decisions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('submission_id', sa.Uuid(), nullable=False),
    sa.Column('application_id', sa.Uuid(), nullable=False),
    sa.Column('insurer_id', sa.Uuid(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('decision', sa.String(length=40), nullable=False),
    sa.Column('reason', sa.Text(), nullable=False),
    sa.Column('approved_amount', sa.Integer(), nullable=True),
    sa.Column('conditions', sa.JSON(), nullable=False),
    sa.Column('missing_requirements', sa.JSON(), nullable=False),
    sa.Column('rule_results', sa.JSON(), nullable=False),
    sa.Column('reference_number', sa.String(length=60), nullable=False),
    sa.Column('decided_by', sa.String(length=30), nullable=False),
    sa.Column('reviewer_user_id', sa.Uuid(), nullable=True),
    sa.Column('engine_version', sa.String(length=40), nullable=False),
    sa.Column('responded_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['application_id'], ['insurance_applications.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['insurer_id'], ['simulated_insurers.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reviewer_user_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['submission_id'], ['insurer_submissions.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference_number'),
    sa.UniqueConstraint('submission_id', 'sequence', name='uq_insurer_decision_sequence')
    )
    op.create_index('ix_insurer_decisions_application_id', 'insurer_decisions', ['application_id'], unique=False)
    op.create_index('ix_insurer_decisions_insurer_id', 'insurer_decisions', ['insurer_id'], unique=False)
    op.create_index('ix_insurer_decisions_reviewer_user_id', 'insurer_decisions', ['reviewer_user_id'], unique=False)
    op.create_index('ix_insurer_decisions_submission_id', 'insurer_decisions', ['submission_id'], unique=False)

    if op.get_bind().dialect.name == "postgresql":
        op.execute(IMMUTABLE_FUNCTION)
        for table in IMMUTABLE_TABLES:
            op.execute(f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION prevent_insurer_history_change()")
            op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION prevent_insurer_history_change()")


def downgrade() -> None:
    # Dropping the tables removes their triggers; the shared function is dropped last.
    op.drop_index('ix_insurer_decisions_submission_id', table_name='insurer_decisions')
    op.drop_index('ix_insurer_decisions_reviewer_user_id', table_name='insurer_decisions')
    op.drop_index('ix_insurer_decisions_insurer_id', table_name='insurer_decisions')
    op.drop_index('ix_insurer_decisions_application_id', table_name='insurer_decisions')
    op.drop_table('insurer_decisions')
    op.drop_index('ix_insurer_submissions_submitted_by_user_id', table_name='insurer_submissions')
    op.drop_index('ix_insurer_submissions_previous_submission_id', table_name='insurer_submissions')
    op.drop_index('ix_insurer_submissions_policy_version_id', table_name='insurer_submissions')
    op.drop_index('ix_insurer_submissions_insurer_id', table_name='insurer_submissions')
    op.drop_index('ix_insurer_submissions_eligibility_check_id', table_name='insurer_submissions')
    op.drop_index('ix_insurer_submissions_application_id', table_name='insurer_submissions')
    op.drop_table('insurer_submissions')
    op.drop_table('simulated_insurers')
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS prevent_insurer_history_change()")
