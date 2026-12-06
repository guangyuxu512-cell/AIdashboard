"""Store a user's MirageAgent display preferences independently of devices."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261206_0064"
down_revision = "20261206_0063"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "overview_user_preferences",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("preferences", JSONB(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("version > 0", name=op.f("ck_overview_user_preferences_version_positive")),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Overview preference downgrade requires an isolated Feature database")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) not in {
        "control_center_feat_overview_preferences", "control_center_feat_rpa_native_readiness",
    }:
        raise RuntimeError("Overview preferences must be retained outside the isolated Feature database")
    connection.execute(sa.text("LOCK TABLE overview_user_preferences IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM overview_user_preferences)")):
        raise RuntimeError("Overview preferences exist; retain the table")
    op.drop_table("overview_user_preferences")
