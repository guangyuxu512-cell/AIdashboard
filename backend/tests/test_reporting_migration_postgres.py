"""Verify the projection migration on an independently disposable database."""
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, insert, make_url, text

from app.core.config import get_settings
from app.modules.reporting.models import ReportingEvent


pytestmark = pytest.mark.integration


def test_backfill_existing_history_and_refuse_destructive_downgrade():
    if not os.environ.get("BACKEND_REPORTING_DATABASE_URL"):
        pytest.skip("a dedicated reporting PostgreSQL URL is required")
    url = make_url(os.environ["BACKEND_REPORTING_DATABASE_URL"])
    assert url.host == "127.0.0.1" and url.port == 55499
    assert url.database == "control_center_feat_ai_reporting_migration_v5_20261202"
    get_settings.cache_clear()
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "reporting-alembic.ini"))
    cfg.set_main_option("script_location", str(root / "reporting_migrations"))
    command.upgrade(cfg, "reporting_0001")
    engine = create_engine(url)
    base = datetime(2026, 12, 2, tzinfo=UTC)
    with engine.begin() as connection:
        assert connection.scalar(text("select current_database()")) == url.database
        rows = []
        for index in range(10000):
            task, sequence = index % 2500, index // 2500 + 1
            rows.append({
                "source": "migration-test", "event_id": f"event-{index}", "event_type": "work.status",
                "occurred_at": base + timedelta(seconds=5-sequence), "accepted_at": base + timedelta(minutes=1),
                "subject_type": "product", "subject_id": f"product-{task}", "group_id": "original-group",
                "task_id": f"task-{task}", "state_sequence": sequence,
                "status": "completed" if sequence == 4 else "working", "digest": "0" * 64, "payload": {},
            })
        connection.execute(insert(ReportingEvent), rows)
    command.upgrade(cfg, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("select version_num from reporting_alembic_version")) == "reporting_0010"
        assert connection.scalar(text("select count(*) from reporting_events")) == 10000
        assert connection.scalar(text("select count(*) from reporting_work_current")) == 2500
        assert connection.scalar(text("select count(*) from reporting_work_current where state_sequence != 4")) == 0
    with pytest.raises(RuntimeError, match="Retain group AI status history"):
        command.downgrade(cfg, "reporting_0005")
    with engine.connect() as connection:
        assert connection.scalar(text("select count(*) from reporting_events")) == 10000
        assert connection.scalar(text("select count(*) from reporting_work_current")) == 2500
    from uuid import uuid4
    from sqlalchemy.orm import Session
    from app.siyu_log_agent import LogRecord
    from app.modules.reporting.log_service import LogService

    with Session(engine) as db:
        LogService(db).local(LogRecord(schema_version="1.0", event_id=uuid4(), occurred_at=base,
                            source="reporting", category="runtime", level="info", event_type="started"))
    with pytest.raises(RuntimeError, match="Retain logs"):
        command.downgrade(cfg, "reporting_0008")
    with engine.connect() as connection:
        assert connection.scalar(text("select version_num from reporting_alembic_version")) == "reporting_0010"
        assert connection.scalar(text("select count(*) from reporting_logs")) == 1
    engine.dispose()
