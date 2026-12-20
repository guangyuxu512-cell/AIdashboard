"""Per-device software policy. Optional for old guards and backends."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261220_0066"
down_revision = "20261207_0065"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "device_software",
        sa.Column("device_id", sa.Uuid(), sa.ForeignKey("devices.device_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("policy", JSONB(), nullable=False),
        sa.Column("changed_by", sa.Uuid(), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("report_sequence", sa.BigInteger(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observed", JSONB(), nullable=True),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Retain device software policies")
    con = op.get_bind()
    if con.scalar(sa.text("SELECT current_database()")) not in {
        "control_center_feat_watchdog_reporting", "control_center_feat_rpa_native_readiness",
    }:
        raise RuntimeError("Software policies must be retained outside the isolated Feature database")
    con.execute(sa.text("LOCK TABLE device_software IN ACCESS EXCLUSIVE MODE"))
    if con.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM device_software)")):
        raise RuntimeError("Device software records exist; retain the table")
    op.drop_table("device_software")
