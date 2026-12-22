from datetime import datetime, timedelta

from sqlalchemy import String, and_, delete, func, literal_column, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased

from app.siyu_log_agent import EXECUTION_STEPS

from .models import ReportingLog as Log


def _field(row, name):
    # Constant keys keep the expression index usable even with prepared statements.
    return row.payload.op("->>", return_type=String())(literal_column(f"'{name}'"))


def _links():
    """Only authenticated server observations can join an executor to a ledger row."""
    anchor = aliased(Log)
    step = _field(Log, "step")
    shop = _field(Log, "shopId") == _field(anchor, "shopId")
    observed = and_(anchor.source == "operations-center", _field(anchor, "eventType") == "ledger.observe")
    return select(Log.source, Log.event_id, anchor.ledger_task_id).join(
        anchor, _field(Log, "taskId") == _field(anchor, "taskId")
    ).where(
        anchor.ledger_task_id.is_not(None), anchor.category == "operation", Log.ledger_task_id.is_(None),
        Log.category == "runtime", _field(Log, "deviceId").is_not(None),
        or_(
            and_(observed, _field(anchor, "area") == "sourcing", _field(anchor, "objectType") == "candidate",
                 Log.source == "sourcing-1688", step.in_(("search", "detail", "shipping", "receipt"))),
            and_(observed, _field(anchor, "area") == "selection", _field(anchor, "objectType") == "candidate",
                 Log.source == "workstation", step == "selection", shop),
            and_(observed, _field(anchor, "area") == "products", _field(anchor, "objectType") == "product",
                 Log.source == "workstation", step == "marketing", shop),
            and_(anchor.source == "product-library", _field(anchor, "eventType") == "ledger.mirror",
                 Log.source == "listing-tool", step != "session", shop,
                 _field(Log, "objectType") == "product", _field(anchor, "objectType") == "product",
                 _field(Log, "objectId") == _field(anchor, "objectId")),
        ))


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

    def associations(self, rows):
        keys = [(r.source, r.event_id) for r in rows if r.ledger_task_id is None
                and r.source in EXECUTION_STEPS and r.payload.get("taskId")]
        if not keys:
            return {}
        by_event = {}
        for source, event_id, identified in self.session.execute(_links().where(
                tuple_(Log.source, Log.event_id).in_(keys)).distinct()):
            by_event.setdefault((source, event_id), set()).add(identified)
        # One marketing execution may cover multiple products. Never pick an arbitrary one.
        return {key: next(iter(ids)) for key, ids in by_event.items() if len(ids) == 1}

    def search(self, *, source, category, level, start, end, ledger_id, request_id, cursor, limit, task_id=None, executors=False):
        where = [Log.occurred_at >= start, Log.occurred_at < end]
        for col, value in [(Log.source, source), (Log.category, category), (Log.level, level),
                           (Log.request_id, request_id)]:
            if value is not None:
                where.append(col == value)
        # Old dashboards validate an exact four-source enum, including the summary.
        if not executors and source is None:
            where.append(Log.source.not_in(tuple(EXECUTION_STEPS)))
        if task_id is not None:
            where.append(_field(Log, "taskId") == str(task_id))
        if ledger_id is not None:
            if source in EXECUTION_STEPS or (executors and source is None):
                links = _links()
                linked = links.where(links.selected_columns.ledger_task_id == ledger_id).subquery()
                direct = select(Log.source, Log.event_id).where(Log.ledger_task_id == ledger_id)
                matches = direct.union_all(select(linked.c.source, linked.c.event_id))
                where.append(tuple_(Log.source, Log.event_id).in_(matches))
            else:
                where.append(Log.ledger_task_id == ledger_id)
        counts = self._counts(where)
        key = (Log.occurred_at, Log.source, Log.event_id)
        if cursor:
            where.append(tuple_(*key) < tuple_(*cursor))
        rows = self.session.scalars(select(Log).where(*where).order_by(
            *(c.desc() for c in key)).limit(limit + 1)).all()
        return rows, counts

    def _expired_holds(self, rows):
        """Keep evidence until Operations confirms closure, even for shared executions."""
        linked = {}
        keys = []
        for row in rows:
            key = row.source, row.event_id
            if row.ledger_task_id:
                linked[key] = {row.ledger_task_id}
            elif row.source in EXECUTION_STEPS and row.payload.get("taskId"):
                keys.append(key)
        if keys:
            for source, event, task in self.session.execute(_links().where(
                    tuple_(Log.source, Log.event_id).in_(keys))):
                linked.setdefault((source, event), set()).add(task)
        closed = set()
        if linked:
            # An authenticated, committed Ops closure. An execution ACK alone does not settle a task.
            closed.update(self.session.scalars(select(Log.ledger_task_id).where(
                Log.ledger_task_id.in_(set.union(*linked.values())),
                Log.source == "operations-center", Log.category == "operation",
                _field(Log, "area") == "ledger", _field(Log, "eventType") == "task.change",
                _field(Log, "operation") == "ledger.observe")))
        holds = {key for key, ids in linked.items() if ids - closed}
        # A close observation must outlive its anchors, even across expiry batches.
        markers = {r.ledger_task_id: (r.source, r.event_id) for r in rows
                   if r.ledger_task_id in closed and r.source == "operations-center"
                   and r.payload.get("eventType") == "task.change" and r.payload.get("area") == "ledger"
                   and r.payload.get("operation") == "ledger.observe"}
        if markers:
            others = select(Log.ledger_task_id).where(Log.ledger_task_id.in_(list(markers)),
                tuple_(Log.source, Log.event_id).not_in(list(markers.values()))).distinct()
            holds.update(markers[task] for task in self.session.scalars(others))
        return holds

    def expire(self, now: datetime, limit: int):
        rows = self.session.scalars(select(Log).where(Log.expires_at <= now).order_by(
            Log.expires_at).limit(limit).with_for_update(skip_locked=True)).all()
        holds = self._expired_holds(rows)
        removable = []
        for row in rows:
            key = row.source, row.event_id
            if key in holds:
                # Recheck later without blocking the expiry index or changing the original event.
                row.expires_at = now + timedelta(days=1)
            else:
                removable.append(key)
        if not removable:
            return 0
        stmt = delete(Log).where(tuple_(Log.source, Log.event_id).in_(removable)).execution_options(synchronize_session=False)
        return self.session.execute(stmt).rowcount

    def size(self):
        if not self.pg:
            return None
        return self.session.scalar(text("SELECT pg_total_relation_size('reporting_logs')"))
