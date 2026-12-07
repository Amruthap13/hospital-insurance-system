"""Phase 9: discharge management.

Revision ID: 20261205_0015
Revises: 20261205_0014

Adds:

* ``clinical_notes`` - append-only clinical records (final diagnosis, treatment summary,
  discharge recommendations, summary and instructions); a new note supersedes, never
  overwrites, the previous one;
* ``discharge_policies`` - configurable, versioned discharge business rules;
* ``billing_statements`` - append-only, versioned hospital bills per admission;
* ``patient_payments`` - append-only patient payments;
* ``discharge_events`` - append-only discharge history (state changes, billing, payments,
  resolved requirements and authorized exceptions);
* new nullable columns on the existing ``discharges`` table for the final discharge record,
  plus one discharge per admission.

On PostgreSQL, triggers reject UPDATE, DELETE and TRUNCATE on the append-only tables, on
``discharges`` and on the existing ``treatment_status_history``. Purely additive: existing
data is untouched. Downgrading drops the new tables and columns and therefore their data.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "20261205_0015"
down_revision: str | None = "20261205_0014"
branch_labels = None
depends_on = None

APPEND_ONLY_TABLES = ("clinical_notes", "billing_statements", "patient_payments", "discharge_events",
                      "discharges", "treatment_status_history")
EXISTING_TABLES = ("discharges", "treatment_status_history")  # keep existing after downgrade

APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION prevent_append_only_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not permitted', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table('discharge_policies',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=50), nullable=False),
    sa.Column('rules', sa.JSON(), nullable=False),
    sa.Column('rules_version', sa.Integer(), nullable=False),
    sa.Column('updated_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['updated_by_user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code')
    )
    op.create_index('ix_discharge_policies_updated_by_user_id', 'discharge_policies', ['updated_by_user_id'], unique=False)
    op.create_table('billing_statements',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('admission_id', sa.Uuid(), nullable=False),
    sa.Column('patient_id', sa.Uuid(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('line_items', sa.JSON(), nullable=False),
    sa.Column('total_amount', sa.Integer(), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('recorded_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['admission_id'], ['admissions.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['patient_id'], ['patients.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['recorded_by_user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('admission_id', 'version', name='uq_billing_statement_version')
    )
    op.create_index('ix_billing_statements_admission_id', 'billing_statements', ['admission_id'], unique=False)
    op.create_index('ix_billing_statements_patient_id', 'billing_statements', ['patient_id'], unique=False)
    op.create_index('ix_billing_statements_recorded_by_user_id', 'billing_statements', ['recorded_by_user_id'], unique=False)
    op.create_table('discharge_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('admission_id', sa.Uuid(), nullable=False),
    sa.Column('patient_id', sa.Uuid(), nullable=False),
    sa.Column('event_type', sa.String(length=40), nullable=False),
    sa.Column('previous_state', sa.String(length=30), nullable=True),
    sa.Column('state', sa.String(length=30), nullable=False),
    sa.Column('code', sa.String(length=80), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.Column('actor_user_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['admission_id'], ['admissions.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['patient_id'], ['patients.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_discharge_events_actor_user_id', 'discharge_events', ['actor_user_id'], unique=False)
    op.create_index('ix_discharge_events_admission_id', 'discharge_events', ['admission_id'], unique=False)
    op.create_index('ix_discharge_events_patient_id', 'discharge_events', ['patient_id'], unique=False)
    op.create_table('patient_payments',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('admission_id', sa.Uuid(), nullable=False),
    sa.Column('patient_id', sa.Uuid(), nullable=False),
    sa.Column('amount', sa.Integer(), nullable=False),
    sa.Column('method', sa.String(length=30), nullable=False),
    sa.Column('reference', sa.String(length=120), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('recorded_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['admission_id'], ['admissions.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['patient_id'], ['patients.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['recorded_by_user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_patient_payments_admission_id', 'patient_payments', ['admission_id'], unique=False)
    op.create_index('ix_patient_payments_patient_id', 'patient_payments', ['patient_id'], unique=False)
    op.create_index('ix_patient_payments_recorded_by_user_id', 'patient_payments', ['recorded_by_user_id'], unique=False)
    op.create_table('clinical_notes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('patient_id', sa.Uuid(), nullable=False),
    sa.Column('admission_id', sa.Uuid(), nullable=True),
    sa.Column('treatment_id', sa.Uuid(), nullable=True),
    sa.Column('author_user_id', sa.Uuid(), nullable=False),
    sa.Column('author_doctor_id', sa.Uuid(), nullable=True),
    sa.Column('note_type', sa.String(length=40), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('document_id', sa.Uuid(), nullable=True),
    sa.Column('supersedes_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['admission_id'], ['admissions.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['author_doctor_id'], ['doctors.id'], ),
    sa.ForeignKeyConstraint(['author_user_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['patient_id'], ['patients.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['supersedes_id'], ['clinical_notes.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['treatment_id'], ['treatments.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_clinical_notes_admission_id', 'clinical_notes', ['admission_id'], unique=False)
    op.create_index('ix_clinical_notes_author_doctor_id', 'clinical_notes', ['author_doctor_id'], unique=False)
    op.create_index('ix_clinical_notes_author_user_id', 'clinical_notes', ['author_user_id'], unique=False)
    op.create_index('ix_clinical_notes_document_id', 'clinical_notes', ['document_id'], unique=False)
    op.create_index('ix_clinical_notes_patient_id', 'clinical_notes', ['patient_id'], unique=False)
    op.create_index('ix_clinical_notes_supersedes_id', 'clinical_notes', ['supersedes_id'], unique=False)
    op.create_index('ix_clinical_notes_treatment_id', 'clinical_notes', ['treatment_id'], unique=False)
    op.add_column('discharges', sa.Column('reference_number', sa.String(length=60), nullable=True))
    op.add_column('discharges', sa.Column('discharged_by_user_id', sa.Uuid(), nullable=True))
    op.add_column('discharges', sa.Column('final_diagnosis', sa.Text(), nullable=True))
    op.add_column('discharges', sa.Column('treatment_summary', sa.Text(), nullable=True))
    op.add_column('discharges', sa.Column('discharge_recommendations', sa.Text(), nullable=True))
    op.add_column('discharges', sa.Column('discharge_instructions', sa.Text(), nullable=True))
    op.add_column('discharges', sa.Column('summary_document_id', sa.Uuid(), nullable=True))
    op.add_column('discharges', sa.Column('insurance_application_id', sa.Uuid(), nullable=True))
    op.add_column('discharges', sa.Column('insurance_decision_id', sa.Uuid(), nullable=True))
    op.add_column('discharges', sa.Column('insurance_decision_reference', sa.String(length=60), nullable=True))
    op.add_column('discharges', sa.Column('insurance', sa.JSON(), nullable=True))
    op.add_column('discharges', sa.Column('billing', sa.JSON(), nullable=True))
    op.add_column('discharges', sa.Column('validation', sa.JSON(), nullable=True))
    op.add_column('discharges', sa.Column('administrative_notes', sa.Text(), nullable=True))
    op.add_column('discharges', sa.Column('created_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_discharges_discharged_by_user_id', 'discharges', ['discharged_by_user_id'], unique=False)
    op.create_index('ix_discharges_insurance_application_id', 'discharges', ['insurance_application_id'], unique=False)
    op.create_index('ix_discharges_insurance_decision_id', 'discharges', ['insurance_decision_id'], unique=False)
    op.create_index('ix_discharges_summary_document_id', 'discharges', ['summary_document_id'], unique=False)
    op.create_unique_constraint('uq_discharge_admission', 'discharges', ['admission_id'])
    op.create_unique_constraint('discharges_reference_number_key', 'discharges', ['reference_number'])
    op.create_foreign_key('discharges_insurance_decision_id_fkey', 'discharges', 'insurer_decisions', ['insurance_decision_id'], ['id'], ondelete='RESTRICT')
    op.create_foreign_key('discharges_summary_document_id_fkey', 'discharges', 'documents', ['summary_document_id'], ['id'], ondelete='RESTRICT')
    op.create_foreign_key('discharges_discharged_by_user_id_fkey', 'discharges', 'users', ['discharged_by_user_id'], ['id'])
    op.create_foreign_key('discharges_insurance_application_id_fkey', 'discharges', 'insurance_applications', ['insurance_application_id'], ['id'], ondelete='RESTRICT')

    if op.get_bind().dialect.name == "postgresql":
        op.execute(APPEND_ONLY_FUNCTION)
        for table in APPEND_ONLY_TABLES:
            op.execute(f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION prevent_append_only_change()")
            op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION prevent_append_only_change()")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in EXISTING_TABLES:  # the new tables take their triggers with them
            op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
            op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
    op.drop_constraint('discharges_insurance_application_id_fkey', 'discharges', type_='foreignkey')
    op.drop_constraint('discharges_discharged_by_user_id_fkey', 'discharges', type_='foreignkey')
    op.drop_constraint('discharges_summary_document_id_fkey', 'discharges', type_='foreignkey')
    op.drop_constraint('discharges_insurance_decision_id_fkey', 'discharges', type_='foreignkey')
    op.drop_constraint('discharges_reference_number_key', 'discharges', type_='unique')
    op.drop_constraint('uq_discharge_admission', 'discharges', type_='unique')
    op.drop_index('ix_discharges_summary_document_id', table_name='discharges')
    op.drop_index('ix_discharges_insurance_decision_id', table_name='discharges')
    op.drop_index('ix_discharges_insurance_application_id', table_name='discharges')
    op.drop_index('ix_discharges_discharged_by_user_id', table_name='discharges')
    op.drop_column('discharges', 'created_at')
    op.drop_column('discharges', 'administrative_notes')
    op.drop_column('discharges', 'validation')
    op.drop_column('discharges', 'billing')
    op.drop_column('discharges', 'insurance')
    op.drop_column('discharges', 'insurance_decision_reference')
    op.drop_column('discharges', 'insurance_decision_id')
    op.drop_column('discharges', 'insurance_application_id')
    op.drop_column('discharges', 'summary_document_id')
    op.drop_column('discharges', 'discharge_instructions')
    op.drop_column('discharges', 'discharge_recommendations')
    op.drop_column('discharges', 'treatment_summary')
    op.drop_column('discharges', 'final_diagnosis')
    op.drop_column('discharges', 'discharged_by_user_id')
    op.drop_column('discharges', 'reference_number')
    op.drop_index('ix_clinical_notes_treatment_id', table_name='clinical_notes')
    op.drop_index('ix_clinical_notes_supersedes_id', table_name='clinical_notes')
    op.drop_index('ix_clinical_notes_patient_id', table_name='clinical_notes')
    op.drop_index('ix_clinical_notes_document_id', table_name='clinical_notes')
    op.drop_index('ix_clinical_notes_author_user_id', table_name='clinical_notes')
    op.drop_index('ix_clinical_notes_author_doctor_id', table_name='clinical_notes')
    op.drop_index('ix_clinical_notes_admission_id', table_name='clinical_notes')
    op.drop_table('clinical_notes')
    op.drop_index('ix_patient_payments_recorded_by_user_id', table_name='patient_payments')
    op.drop_index('ix_patient_payments_patient_id', table_name='patient_payments')
    op.drop_index('ix_patient_payments_admission_id', table_name='patient_payments')
    op.drop_table('patient_payments')
    op.drop_index('ix_discharge_events_patient_id', table_name='discharge_events')
    op.drop_index('ix_discharge_events_admission_id', table_name='discharge_events')
    op.drop_index('ix_discharge_events_actor_user_id', table_name='discharge_events')
    op.drop_table('discharge_events')
    op.drop_index('ix_billing_statements_recorded_by_user_id', table_name='billing_statements')
    op.drop_index('ix_billing_statements_patient_id', table_name='billing_statements')
    op.drop_index('ix_billing_statements_admission_id', table_name='billing_statements')
    op.drop_table('billing_statements')
    op.drop_index('ix_discharge_policies_updated_by_user_id', table_name='discharge_policies')
    op.drop_table('discharge_policies')
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS prevent_append_only_change()")
