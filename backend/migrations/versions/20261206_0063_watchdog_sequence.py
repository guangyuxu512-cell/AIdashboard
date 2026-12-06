"""Fence device watchdog snapshots and store listing windows compatibly."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261206_0063"
down_revision = "20261202_0062"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("device_watchdog_status", sa.Column("report_sequence", sa.BigInteger(), nullable=True))
    op.add_column("device_watchdog_status", sa.Column("listing_windows", JSONB(), nullable=False,
                                                       server_default=sa.text("'[]'::jsonb")))
    op.add_column("device_watchdog_status", sa.Column("listing_windows_received_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("report_sequence_positive", "device_watchdog_status",
                               "report_sequence IS NULL OR report_sequence > 0")
    op.create_check_constraint("listing_windows_limit", "device_watchdog_status",
                               "jsonb_typeof(listing_windows) = 'array' AND jsonb_array_length(listing_windows) <= 1000")


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Watchdog downgrade requires its isolated Feature database")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) not in {
        "control_center_feat_listing_watchdog_order", "control_center_feat_rpa_native_readiness",
    }:
        raise RuntimeError("Watchdog sequencing is retained outside its isolated Feature database")
    connection.execute(sa.text("LOCK TABLE device_watchdog_status IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM device_watchdog_status "
                                 "WHERE report_sequence IS NOT NULL OR jsonb_array_length(listing_windows) > 0)")):
        raise RuntimeError("New watchdog reports exist; retain the sequencing schema")
    op.drop_constraint(op.f("ck_device_watchdog_status_listing_windows_limit"), "device_watchdog_status", type_="check")
    op.drop_constraint(op.f("ck_device_watchdog_status_report_sequence_positive"), "device_watchdog_status", type_="check")
    op.drop_column("device_watchdog_status", "listing_windows_received_at")
    op.drop_column("device_watchdog_status", "listing_windows")
    op.drop_column("device_watchdog_status", "report_sequence")
