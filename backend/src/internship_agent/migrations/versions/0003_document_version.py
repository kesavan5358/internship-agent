"""Prevent concurrent document generations from claiming the same version."""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("uq_document_version", "document", ["job_id", "kind", "version"], unique=True)


def downgrade():
    op.drop_index("uq_document_version", table_name="document")
