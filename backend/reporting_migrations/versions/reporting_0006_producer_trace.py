"""Record which authorized token accepted each event, without its value."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0006"
down_revision = "reporting_0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reporting_events", sa.Column("producer_token_id", sa.Uuid(), nullable=True))
    op.create_index("ix_reporting_events_token_date", "reporting_events", ["producer_token_id", "occurred_at"])


def downgrade():
    raise RuntimeError("Retain reporting producer trace")
