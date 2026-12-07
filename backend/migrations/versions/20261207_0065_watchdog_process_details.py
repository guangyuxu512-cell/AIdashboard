"""Keep optional watchdog process details out of the legacy closed contract."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "20261207_0065"
down_revision = "20261206_0064"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "device_watchdog_process_details",
        sa.Column("device_id", sa.Uuid(), sa.ForeignKey("device_watchdog_status.device_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("snapshot_received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report_sequence", sa.BigInteger(), nullable=True),
        sa.Column("process_states", JSONB(), nullable=False),
        sa.CheckConstraint("jsonb_typeof(process_states) = 'object'", name=op.f("ck_device_watchdog_process_details_process_states_object")),
        sa.CheckConstraint("report_sequence IS NULL OR report_sequence > 0", name=op.f("ck_device_watchdog_process_details_report_sequence_positive")),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Watchdog process details downgrade requires the isolated Feature database")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) not in {
        "control_center_feat_watchdog_reporting", "control_center_feat_rpa_native_readiness",
    }:
        raise RuntimeError("Watchdog process details must be retained outside the isolated Feature database")
    connection.execute(sa.text("LOCK TABLE device_watchdog_process_details IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM device_watchdog_process_details)")):
        raise RuntimeError("Watchdog process details exist; retain the table")
    op.drop_table("device_watchdog_process_details")
