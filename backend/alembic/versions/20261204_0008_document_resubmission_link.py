"""Link corrected uploads to the rejected document they replace."""

from collections.abc import Sequence
from alembic import op
import sqlalchemy as sa

revision: str = "20261204_0008"
down_revision: str | None = "20261204_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("resubmission_of_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_documents_resubmission_of_id", "documents", "documents", ["resubmission_of_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_documents_resubmission_of_id", "documents", ["resubmission_of_id"])


def downgrade() -> None:
    op.drop_index("ix_documents_resubmission_of_id", table_name="documents")
    op.drop_constraint("fk_documents_resubmission_of_id", "documents", type_="foreignkey")
    op.drop_column("documents", "resubmission_of_id")
