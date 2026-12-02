"""Audit source bindings without storing credential values."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0005"
down_revision = "reporting_0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reporting_source_token_audit",
        sa.Column("audit_id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(80), nullable=False),
        sa.Column("token_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_reporting_source_token_audit_source_date", "reporting_source_token_audit", ["source", "created_at"])


def downgrade():
    raise RuntimeError("Retain reporting source authorization audit")
