"""Add secure insurance-document metadata, processing outputs, and review history."""

from collections.abc import Sequence
from alembic import op
import sqlalchemy as sa

revision: str = "20261204_0007"
down_revision: str | None = "20261204_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("documents", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("documents", sa.Column("document_type", sa.String(length=80), nullable=True))
    op.alter_column("documents", "status", type_=sa.String(length=30), existing_type=sa.String(length=20))
    op.create_index("ix_documents_content_hash", "documents", ["content_hash"])
    op.alter_column("documents", "file_size", server_default=None)
    op.create_table(
        "document_status_history",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("previous_status", sa.String(length=30), nullable=True), sa.Column("new_status", sa.String(length=30), nullable=False),
        sa.Column("changed_by_user_id", sa.Uuid(), nullable=True), sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False), sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["changed_by_user_id"], ["users.id"], ondelete="SET NULL"), sa.PrimaryKeyConstraint("id"))
    op.create_index("ix_document_status_history_document_id", "document_status_history", ["document_id"])
    for table, columns in {
        "document_ocr": [("document_id", sa.Uuid(), False), ("text", sa.Text(), True), ("error", sa.Text(), True), ("processed_at", sa.DateTime(timezone=True), True)],
        "document_classifications": [("document_id", sa.Uuid(), False), ("document_type", sa.String(length=80), False), ("confidence", sa.Integer(), True), ("method", sa.String(length=30), False), ("needs_review", sa.Boolean(), False), ("classified_at", sa.DateTime(timezone=True), False)],
        "document_extractions": [("document_id", sa.Uuid(), False), ("fields", sa.JSON(), False), ("missing_fields", sa.JSON(), False), ("uncertain_fields", sa.JSON(), False), ("method", sa.String(length=30), False), ("extracted_at", sa.DateTime(timezone=True), False)],
    }.items():
        cols = [sa.Column("id", sa.Uuid(), nullable=False)]
        for name, typ, nullable in columns:
            default = sa.text("'{}'") if name == "fields" else sa.text("'[]'") if name in {"missing_fields", "uncertain_fields"} else None
            cols.append(sa.Column(name, typ, nullable=nullable, unique=name == "document_id", server_default=default))
        cols += [sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"), sa.PrimaryKeyConstraint("id")]
        op.create_table(table, *cols)
    op.create_index("ix_document_ocr_document_id", "document_ocr", ["document_id"], unique=True)
    op.create_index("ix_document_classifications_document_id", "document_classifications", ["document_id"], unique=True)
    op.create_index("ix_document_extractions_document_id", "document_extractions", ["document_id"], unique=True)


def downgrade() -> None:
    for table in ("document_extractions", "document_classifications", "document_ocr"):
        op.drop_index(f"ix_{table}_document_id", table_name=table); op.drop_table(table)
    op.drop_index("ix_document_status_history_document_id", table_name="document_status_history"); op.drop_table("document_status_history")
    op.drop_index("ix_documents_content_hash", table_name="documents")
    op.alter_column("documents", "status", type_=sa.String(length=20), existing_type=sa.String(length=30))
    op.drop_column("documents", "document_type"); op.drop_column("documents", "content_hash"); op.drop_column("documents", "file_size")
