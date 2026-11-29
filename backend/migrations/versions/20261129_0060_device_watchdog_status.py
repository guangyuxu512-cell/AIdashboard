"""Keep a non-sensitive watchdog snapshot separate from shop and task state."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261129_0060"
down_revision = "20261124_0059"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "device_watchdog_status",
        sa.Column("device_id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("items", JSONB(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.device_id"], ondelete="RESTRICT"),
        sa.CheckConstraint("jsonb_typeof(items) = 'array'", name="items_array"),
        sa.CheckConstraint("jsonb_array_length(items) <= 100", name="items_limit"),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Watchdog downgrade requires an isolated Feature database")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) != "control_center_feat_watchdog_reporting":
        raise RuntimeError("Watchdog status is retained outside its isolated Feature database")
    connection.execute(sa.text("LOCK TABLE device_watchdog_status IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM device_watchdog_status LIMIT 1)")):
        raise RuntimeError("Watchdog reports exist; retain the status table")
    op.drop_table("device_watchdog_status")
