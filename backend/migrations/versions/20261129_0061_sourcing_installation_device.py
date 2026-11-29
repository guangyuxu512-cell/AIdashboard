"""Record explicitly verified 1688 installation to device associations."""
from alembic import op
import sqlalchemy as sa

revision = "20261129_0061"
down_revision = "20261129_0060"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "device_sourcing_installations",
        sa.Column("installation_id", sa.Uuid(), primary_key=True),
        sa.Column("host_name", sa.String(100), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.device_id"], ondelete="RESTRICT"),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Sourcing associations require an isolated Feature database")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) != "control_center_feat_unified_devices":
        raise RuntimeError("Retain sourcing associations outside the Feature database")
    connection.execute(sa.text("LOCK TABLE device_sourcing_installations IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM device_sourcing_installations LIMIT 1)")):
        raise RuntimeError("Sourcing associations exist; retain the table")
    op.drop_table("device_sourcing_installations")
