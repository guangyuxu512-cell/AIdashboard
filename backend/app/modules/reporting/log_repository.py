from datetime import datetime

from sqlalchemy import String, and_, delete, func, literal_column, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased

from app.siyu_log_agent import COLLECTOR, EXECUTION_STEPS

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
        Log.category == "runtime", or_(_field(Log, "deviceId").is_not(None), Log.source == COLLECTOR),
        or_(
            and_(observed, Log.source == COLLECTOR, step.in_(("capture", "receipt")),
                 _field(anchor, "area") == "collection", _field(anchor, "objectType") == "candidate",
                 _field(Log, "objectType") == "candidate", _field(Log, "objectId") == _field(anchor, "objectId")),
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

    def search(self, *, source, category, level, start, end, ledger_id, request_id, cursor, limit, task_id=None,
               executors=False, manager=False, collector=False, signals_only=False, page_only=False):
        where = [Log.occurred_at >= start, Log.occurred_at < end]
        for col, value in [(Log.source, source), (Log.category, category), (Log.level, level),
                           (Log.request_id, request_id)]:
            if value is not None:
                where.append(col == value)
        # Old dashboards validate an exact four-source enum, including the summary.
        if not executors and source is None:
            where.append(Log.source.not_in(tuple(EXECUTION_STEPS)))
        if not collector and source is None:
            where.append(Log.source != COLLECTOR)
        if not manager and source is None:
            where.append(Log.source != "siyu-manager")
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
        counts = [] if page_only else self._counts(where)
        # Count all traffic, page just the evidence that needs review in the overview.
        if signals_only:
            where.append(or_(Log.level.in_(("warning", "error")), _field(Log, "eventType").in_((
                "execution.failed", "execution.expired", "execution.pending", "execution.verify", "execution.retry"))))
        key = (Log.occurred_at, Log.source, Log.event_id)
        if cursor:
            where.append(tuple_(*key) < tuple_(*cursor))
        rows = self.session.scalars(select(Log).where(*where).order_by(
            *(c.desc() for c in key)).limit(limit + 1)).all()
        return rows, counts

    def workstation_recoveries(self, attempts, start, end):
        # Same device, shop, operation and attempt. A delivery ACK is not a recovery.
        keys = [_field(Log, key) for key in ("deviceId", "shopId", "step", "attemptId", "taskId")]
        query = select(*keys, func.max(Log.occurred_at)).where(
            Log.source == "workstation", Log.occurred_at >= start, Log.occurred_at < end,
            _field(Log, "eventType") == "execution.ok", keys[3].in_(attempts)).group_by(*keys)
        return {tuple(row[:-1]): row[-1] for row in self.session.execute(query)}

    def expire(self, now: datetime, limit: int):
        keys = select(Log.source, Log.event_id).where(Log.expires_at <= now).order_by(
            Log.expires_at).limit(limit).with_for_update(skip_locked=True)
        stmt = delete(Log).where(tuple_(Log.source, Log.event_id).in_(keys)).execution_options(synchronize_session=False)
        return self.session.execute(stmt).rowcount

    def size(self):
        if not self.pg:
            return None
        return self.session.scalar(text("SELECT pg_total_relation_size('reporting_logs')"))
