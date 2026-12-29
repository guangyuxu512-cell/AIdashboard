"""Add independent shared keys. Do not convert, copy or delete existing credentials."""
from alembic import op
import sqlalchemy as sa

revision = "20261229_0069"
down_revision = "20261228_0068"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ai_access_keys",
        sa.Column("token_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("owner_user_id", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("ai_access_keys.token_id", ondelete="RESTRICT")),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("grants", sa.JSON(), nullable=False),
        sa.Column("delegate", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revision", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ai_access_keys_parent_id", "ai_access_keys", ["parent_id"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM ai_access_keys)")):
        raise RuntimeError("已有授权记录，保留数据，回退应用版本")
    op.drop_table("ai_access_keys")
