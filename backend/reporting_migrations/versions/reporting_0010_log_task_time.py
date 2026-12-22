"""Execution identifier + time, independent of control center schema."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0010"
down_revision = "reporting_0009"
branch_labels = depends_on = None


def upgrade():
    expression = "ON reporting_logs ((payload ->> 'taskId'), occurred_at)"
    if op.get_bind().dialect.name != "postgresql":
        op.execute("CREATE INDEX ix_log_task_time " + expression)
        return
    # A failed concurrent build can leave an invalid index. Only repair our own target.
    with op.get_context().autocommit_block():
        db = op.get_bind()
        valid = db.scalar(sa.text("""SELECT indisvalid FROM pg_index
            WHERE indexrelid=to_regclass('ix_log_task_time') AND indrelid='reporting_logs'::regclass"""))
        if valid is False:
            op.execute("DROP INDEX CONCURRENTLY ix_log_task_time")
        if not valid:
            op.execute("CREATE INDEX CONCURRENTLY ix_log_task_time " + expression)
        definition = db.scalar(sa.text("SELECT pg_get_indexdef('ix_log_task_time'::regclass)"))
        if "((payload ->> 'taskId'::text)), occurred_at)" not in definition:
            raise RuntimeError("Unexpected log task index definition")


def downgrade():
    # Keep this transactional. An older migration may refuse to discard live data.
    op.drop_index("ix_log_task_time", table_name="reporting_logs")
