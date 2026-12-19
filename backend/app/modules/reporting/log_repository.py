from datetime import datetime

from sqlalchemy import delete, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.siyu_log_agent import EXECUTION_STEPS

from .models import ReportingLog as Log


class LogRepository:
    def __init__(self, session: Session):
        self.session = session
        self.pg = session.get_bind().dialect.name == "postgresql"

    def insert_once(self, **values):
        insert = pg_insert if self.pg else sqlite_insert
        stmt = insert(Log).values(**values).on_conflict_do_nothing(index_elements=["source", "event_id"])
        inserted = self.session.scalar(stmt.returning(Log.event_id))
        row = self.session.get(Log, (values["source"], values["event_id"]), populate_existing=True)
        return row, inserted is None

    def _counts(self, where):
        return self.session.execute(select(Log.source, Log.category, Log.level, func.count(),
            func.sum(Log.payload["count"].as_integer())).where(*where)
            .group_by(Log.source, Log.category, Log.level)).all()

    def exceptions(self, source, start, end):
        return self._counts([Log.source == source, Log.level.in_(("warning", "error")),
                             Log.category.in_(("interface", "runtime")),
                             Log.occurred_at >= start, Log.occurred_at < end])

    def search(self, *, source, category, level, start, end, ledger_id, request_id, cursor, limit, task_id=None, executors=False):
        where = [Log.occurred_at >= start, Log.occurred_at < end]
        for col, value in [(Log.source, source), (Log.category, category), (Log.level, level),
                           (Log.ledger_task_id, ledger_id), (Log.request_id, request_id)]:
            if value is not None:
                where.append(col == value)
        # Old dashboards validate an exact four-source enum, including the summary.
        if not executors and source is None:
            where.append(Log.source.not_in(tuple(EXECUTION_STEPS)))
        if task_id is not None:
            where.append(Log.payload["taskId"].as_string() == str(task_id))
        counts = self._counts(where)
        key = (Log.occurred_at, Log.source, Log.event_id)
        if cursor:
            where.append(tuple_(*key) < tuple_(*cursor))
        rows = self.session.scalars(select(Log).where(*where).order_by(
            *(c.desc() for c in key)).limit(limit + 1)).all()
        return rows, counts

    def expire(self, now: datetime, limit: int):
        keys = select(Log.source, Log.event_id).where(Log.expires_at <= now).order_by(
            Log.expires_at).limit(limit).with_for_update(skip_locked=True)
        stmt = delete(Log).where(tuple_(Log.source, Log.event_id).in_(keys)).execution_options(synchronize_session=False)
        return self.session.execute(stmt).rowcount

    def size(self):
        if not self.pg:
            return None
        return self.session.scalar(text("SELECT pg_total_relation_size('reporting_logs')"))
