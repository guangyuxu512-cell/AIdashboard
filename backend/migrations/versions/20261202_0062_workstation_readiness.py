"""Keep native workstation readiness independent of legacy Worker state."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261202_0062"
down_revision = "20261129_0061"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workstation_readiness",
        sa.Column("device_id", sa.Uuid(), primary_key=True),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("app_version", sa.String(64), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("last_sequence", sa.BigInteger(), nullable=False),
        sa.Column("report_digest", sa.String(64)),
        sa.Column("capabilities", JSONB(), nullable=False),
        sa.Column("inventory_available", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("installation_id", sa.Uuid()),
        sa.Column("shops", JSONB(), nullable=False),
        sa.Column("last_inventory_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["device_id"], ["devices.device_id"], ondelete="RESTRICT"),
        sa.CheckConstraint("generation > 0", name="workstation_generation_positive"),
        sa.CheckConstraint("last_sequence >= 0", name="workstation_sequence_nonnegative"),
        sa.CheckConstraint("report_digest IS NULL OR report_digest ~ '^[0-9a-f]{64}$'", name="workstation_digest_format"),
        sa.CheckConstraint("jsonb_typeof(capabilities) = 'array' AND jsonb_array_length(capabilities) <= 32", name="workstation_capabilities_array"),
        sa.CheckConstraint("jsonb_typeof(shops) = 'array' AND jsonb_array_length(shops) <= 500", name="workstation_shops_array"),
        sa.CheckConstraint("NOT inventory_available OR (installation_id IS NOT NULL AND last_inventory_at IS NOT NULL)", name="workstation_inventory_identity"),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Workstation downgrade requires its isolated Feature database")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) != "control_center_feat_rpa_native_readiness":
        raise RuntimeError("Workstation status is retained outside its isolated Feature database")
    connection.execute(sa.text("LOCK TABLE workstation_readiness IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM workstation_readiness LIMIT 1)")):
        raise RuntimeError("Workstation reports exist; retain the status table")
    op.drop_table("workstation_readiness")
