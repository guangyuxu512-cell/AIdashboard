"""Associate AI grants without guessing owners from old token names."""
from alembic import op
import sqlalchemy as sa


revision = "20261228_0068"
down_revision = "20261220_0067"
branch_labels = None
depends_on = None
EVENT_FK = "fk_api_token_events_token_id_api_tokens"


def upgrade():
    op.create_table(
        "token_ai_owners",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("revision", sa.Uuid(), nullable=False),
    )
    op.create_table(
        "token_ai_grants",
        sa.Column("reference", sa.String(96), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("token_ai_owners.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_token_ai_grants_owner_id", "token_ai_grants", ["owner_id"])
    # Audit history must outlive the credential. Keep the original ID and its index.
    op.drop_constraint(EVENT_FK, "api_token_events", type_="foreignkey")


def downgrade():
    db = op.get_bind()
    if db.scalar(sa.text("SELECT current_database()")) not in {
        "control_center_feat_ai_grants", "control_center_feat_ai_grants_restore",
        "control_center_feat_watchdog_reporting", "control_center_feat_rpa_native_readiness",
    }:
        raise RuntimeError("Only an isolated feature database may be downgraded")
    db.execute(sa.text("LOCK TABLE token_ai_grants, token_ai_owners, api_token_events, api_tokens IN ACCESS EXCLUSIVE MODE"))
    if db.scalar(sa.text("SELECT EXISTS (SELECT FROM token_ai_owners) OR EXISTS "
                         "(SELECT FROM api_token_events e WHERE NOT EXISTS "
                         "(SELECT FROM api_tokens t WHERE t.token_id=e.token_id))")):
        raise RuntimeError("Keep the schema to preserve grant ownership and audit history")
    op.create_foreign_key(EVENT_FK, "api_token_events", "api_tokens", ["token_id"], ["token_id"], ondelete="RESTRICT")
    op.drop_table("token_ai_grants")
    op.drop_table("token_ai_owners")
