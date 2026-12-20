"""Native software options are invisible to the v1 strict policy reader."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261220_0067"
down_revision = "20261220_0066"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("device_software", sa.Column("client_policy", JSONB(), nullable=True))


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Retain device software policies")
    con = op.get_bind()
    if con.scalar(sa.text("SELECT current_database()")) not in {
        "control_center_feat_watchdog_reporting", "control_center_feat_rpa_native_readiness",
    }:
        raise RuntimeError("Retain device software policies outside the isolated Feature database")
    con.execute(sa.text("LOCK TABLE device_software IN ACCESS EXCLUSIVE MODE"))
    if con.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM device_software WHERE client_policy IS NOT NULL)")):
        raise RuntimeError("Device software records exist; retain the column")
    op.drop_column("device_software", "client_policy")
