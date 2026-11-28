"""Timestamp every AI provider call."""

from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("ai_call", recreate="always") as batch_op:
        batch_op.add_column(sa.Column(
            "at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"),
        ))


def downgrade():
    with op.batch_alter_table("ai_call") as batch_op:
        batch_op.drop_column("at")
