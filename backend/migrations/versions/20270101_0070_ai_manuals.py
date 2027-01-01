"""Versioned AI manuals, separate from keys, grants and business ledgers."""
from alembic import op
import sqlalchemy as sa

revision = "20270101_0070"
down_revision = "20261229_0069"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ai_manual_revisions",
        sa.Column("slug", sa.String(64), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("audience", sa.String(32), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("editor_id", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="RESTRICT")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("version > 0", name="positive_version"),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM ai_manual_revisions)")):
        raise RuntimeError("已有手册，保留版本记录并回退应用")
    op.drop_table("ai_manual_revisions")
