from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.modules.reporting.models import ReportingActorCurrent, ReportingEvent, ReportingGroupActorCurrent, ReportingSourceToken, ReportingWorkCurrent
from app.modules.reporting.exceptions import ReportingConflict
from app.modules.reporting.schemas import LISTING_PROGRESS
from app.modules.reporting.snapshot_models import GroupSnapshot, GroupSnapshotCurrent, GroupSnapshotEntry, GroupSnapshotPart


class ReportingRepository:
    def __init__(self, session: Session):
        self.session = session

    def authorized(self, source: str, token_id: UUID) -> bool:
        return self.session.get(ReportingSourceToken, (source, token_id)) is not None

    def get_event(self, source: str, event_id: str) -> ReportingEvent | None:
        return self.session.get(ReportingEvent, (source, event_id))

    def _update_latest(self, model, key: str, value: str, event: ReportingEvent, *, group: bool = False,
                       shop_id: str | None = None) -> None:
        insert_fn = sqlite_insert if self.session.get_bind().dialect.name == "sqlite" else pg_insert
        values = {"source": event.source, key: value, "event_id": event.event_id,
                  "state_sequence": event.state_sequence, "occurred_at": event.occurred_at,
                  "accepted_at": event.accepted_at}
        if group:
            values["group_id"] = event.group_id
        insert = insert_fn(model).values(**values)
        new, current = insert.excluded, model
        is_newer = or_(
            and_(new.state_sequence.is_not(None), current.state_sequence.is_(None)),
            and_(new.state_sequence.is_not(None), current.state_sequence.is_not(None),
                 new.state_sequence > current.state_sequence),
            and_(new.state_sequence.is_(None), current.state_sequence.is_(None),
                 tuple_(new.occurred_at, new.accepted_at, new.event_id) >
                 tuple_(current.occurred_at, current.accepted_at, current.event_id)),
        )
        changes = {"event_id": new.event_id, "state_sequence": new.state_sequence,
                   "occurred_at": new.occurred_at, "accepted_at": new.accepted_at}
        if group:
            changes["group_id"] = new.group_id
        if shop_id is not None:
            stored_shop = select(ReportingEvent.payload["shopId"].as_string()).where(
                ReportingEvent.source == current.source, ReportingEvent.event_id == current.event_id,
            ).correlate(current).scalar_subquery()
            is_newer = and_(is_newer, stored_shop == shop_id)
        statement = insert.on_conflict_do_update(
            index_elements=[current.source, getattr(current, key)], set_=changes, where=is_newer,
        )
        if shop_id is None:
            self.session.execute(statement)
            return
        if self.session.scalar(statement.returning(current.event_id)) is None:
            # A delayed sequence may be accepted into history, but a batch cannot change shops.
            bound_shop = self.session.scalar(select(ReportingEvent.payload["shopId"].as_string())
                .select_from(current).join(ReportingEvent, and_(
                    ReportingEvent.source == current.source, ReportingEvent.event_id == current.event_id,
                )).where(current.source == event.source, getattr(current, key) == value))
            if bound_shop != shop_id:
                raise ReportingConflict()

    def update_current_work(self, event: ReportingEvent) -> None:
        if event.event_type == "work.status":
            shop_id = event.payload["shopId"] if event.payload.get("action") == LISTING_PROGRESS else None
            self._update_latest(ReportingWorkCurrent, "task_id", event.task_id, event, group=True, shop_id=shop_id)

    def update_current_actor(self, event: ReportingEvent) -> None:
        if event.event_type == "actor.status":
            self._update_latest(ReportingActorCurrent, "actor_id", event.subject_id, event)

    def update_current_group_actor(self, event: ReportingEvent) -> None:
        if event.event_type != "group.status":
            return
        model = ReportingGroupActorCurrent
        insert_fn = sqlite_insert if self.session.get_bind().dialect.name == "sqlite" else pg_insert
        statement = insert_fn(model).values(source=event.source, group_id=event.group_id,
            actor_id=event.group_actor_id, event_id=event.event_id, state_sequence=event.state_sequence,
            occurred_at=event.occurred_at, accepted_at=event.accepted_at)
        new = statement.excluded
        statement = statement.on_conflict_do_update(
            index_elements=[model.source, model.group_id, model.actor_id],
            set_={"event_id": new.event_id, "state_sequence": new.state_sequence,
                  "occurred_at": new.occurred_at, "accepted_at": new.accepted_at},
            where=new.state_sequence > model.state_sequence,
        ).returning(model.event_id)
        # Unknown older events indicate a restored sender or out-of-order producer.
        # Duplicate eventIds are checked before this projection is updated.
        if self.session.scalar(statement) is None:
            raise ReportingConflict()

    def events(self, *, source: str | None, group_id: str | None, event_type: str | None,
               action: str | None, shop_id: str | None,
               start: datetime | None, end: datetime | None, page: int, page_size: int,
               cursor: tuple[datetime, str, str] | None = None, result_status: str | None = None):
        query = select(ReportingEvent)
        conditions = []
        if source is not None:
            conditions.append(ReportingEvent.source == source)
        if group_id is not None:
            conditions.append(ReportingEvent.group_id == group_id)
        if event_type is not None:
            conditions.append(ReportingEvent.event_type == event_type)
        if result_status is not None:
            conditions.append(ReportingEvent.status == result_status)
        if action is not None:
            conditions.append(ReportingEvent.payload["action"].as_string() == action)
        if shop_id is not None:
            conditions.append(ReportingEvent.payload["shopId"].as_string() == shop_id)
        if start is not None:
            conditions.append(ReportingEvent.occurred_at >= start)
        if end is not None:
            conditions.append(ReportingEvent.occurred_at < end)
        if cursor is not None:
            when, cursor_source, event_id = cursor
            conditions.append(or_(
                ReportingEvent.occurred_at < when,
                and_(ReportingEvent.occurred_at == when, ReportingEvent.source > cursor_source),
                and_(ReportingEvent.occurred_at == when, ReportingEvent.source == cursor_source,
                     ReportingEvent.event_id > event_id),
            ))
        total = self.session.scalar(select(func.count()).select_from(ReportingEvent).where(*conditions))
        rows = self.session.scalars(query.where(*conditions).order_by(
            ReportingEvent.occurred_at.desc(), ReportingEvent.source, ReportingEvent.event_id,
        ).offset(0 if cursor is not None else (page - 1) * page_size).limit(page_size)).all()
        return rows, total or 0

    def summary(self, start: datetime, end: datetime, source: str | None, page: int, page_size: int):
        action = ReportingEvent.payload["action"].as_string()
        shop_id = ReportingEvent.payload["shopId"].as_string()
        query = select(
            ReportingEvent.source, ReportingEvent.group_id, action, shop_id, ReportingEvent.subject_type,
            ReportingEvent.status, func.count(func.distinct(ReportingEvent.subject_id)),
            func.count(),
        ).where(ReportingEvent.event_type == "item.result", ReportingEvent.occurred_at >= start,
                ReportingEvent.occurred_at < end)
        if source is not None:
            query = query.where(ReportingEvent.source == source)
        query = query.group_by(
            ReportingEvent.source, ReportingEvent.group_id, action, shop_id, ReportingEvent.subject_type,
            ReportingEvent.status,
        )
        total = self.session.scalar(select(func.count()).select_from(query.subquery()))
        rows = self.session.execute(query.order_by(
            ReportingEvent.source, ReportingEvent.group_id, action, shop_id, ReportingEvent.subject_type,
            ReportingEvent.status,
        ).offset((page - 1) * page_size).limit(page_size)).all()
        return rows, total or 0

    def latest_work(self, source: str | None, group_id: str | None, page: int, page_size: int):
        current = ReportingWorkCurrent
        filters = []
        if source is not None:
            filters.append(current.source == source)
        if group_id is not None:
            filters.append(current.group_id == group_id)
        total = self.session.scalar(select(func.count()).select_from(current).where(*filters))
        # Select the bounded page of small projection rows before loading large
        # event payloads; otherwise a tied timestamp can cause thousands of
        # random history reads before LIMIT is applied.
        page_rows = select(current.source, current.event_id, current.occurred_at).where(*filters).order_by(
            current.occurred_at.desc(), current.source, current.event_id,
        ).offset((page - 1) * page_size).limit(page_size).subquery()
        query = select(ReportingEvent).join(
            page_rows, (page_rows.c.source == ReportingEvent.source) & (page_rows.c.event_id == ReportingEvent.event_id),
        )
        rows = self.session.scalars(query.order_by(
            page_rows.c.occurred_at.desc(), page_rows.c.source, page_rows.c.event_id,
        )).all()
        return rows, total or 0

    def latest_actors(self, source: str | None, page: int, page_size: int):
        current = ReportingActorCurrent
        filters = [] if source is None else [current.source == source]
        total = self.session.scalar(select(func.count()).select_from(current).where(*filters))
        page_rows = select(current.source, current.event_id, current.occurred_at).where(*filters).order_by(
            current.occurred_at.desc(), current.source, current.event_id,
        ).offset((page - 1) * page_size).limit(page_size).subquery()
        query = select(ReportingEvent).join(
            page_rows, (page_rows.c.source == ReportingEvent.source) & (page_rows.c.event_id == ReportingEvent.event_id),
        ).order_by(page_rows.c.occurred_at.desc(), page_rows.c.source, page_rows.c.event_id)
        return self.session.scalars(query).all(), total or 0

    def latest_group_actors(self, source: str | None, group_id: str | None, actor_id: str | None,
                            page: int, page_size: int):
        current = ReportingGroupActorCurrent
        filters = []
        if source is not None:
            filters.append(current.source == source)
        if group_id is not None:
            filters.append(current.group_id == group_id)
        if actor_id is not None:
            filters.append(current.actor_id == actor_id)
        total = self.session.scalar(select(func.count()).select_from(current).where(*filters))
        page_rows = select(current.source, current.event_id, current.occurred_at).where(*filters).order_by(
            current.occurred_at.desc(), current.source, current.event_id,
        ).offset((page - 1) * page_size).limit(page_size).subquery()
        query = select(ReportingEvent).join(
            page_rows, (page_rows.c.source == ReportingEvent.source) & (page_rows.c.event_id == ReportingEvent.event_id),
        ).order_by(page_rows.c.occurred_at.desc(), page_rows.c.source, page_rows.c.event_id)
        return self.session.scalars(query).all(), total or 0

    def group_collections(self, source: str | None, page: int, page_size: int):
        current, header = GroupSnapshotCurrent, GroupSnapshot
        filters = [] if source is None else [current.source == source]
        total = self.session.scalar(select(func.count()).select_from(current).where(*filters))
        query = select(current, header).join(header, and_(
            header.source == current.source, header.collection == current.collection,
            header.snapshot_id == current.snapshot_id,
        )).where(*filters).order_by(current.source, current.collection).offset((page - 1) * page_size).limit(page_size)
        return self.session.execute(query).all(), total or 0

    def groups(self, source: str | None, collection: str | None, page: int, page_size: int):
        current, header, entry = GroupSnapshotCurrent, GroupSnapshot, GroupSnapshotEntry
        filters = []
        if source is not None:
            filters.append(current.source == source)
        if collection is not None:
            filters.append(current.collection == collection)
        join_condition = and_(entry.source == current.source, entry.collection == current.collection,
                              entry.snapshot_id == current.snapshot_id)
        total = self.session.scalar(select(func.count()).select_from(current).join(entry, join_condition).where(*filters))
        query = select(entry, header).select_from(current).join(entry, join_condition).join(header, and_(
            header.source == current.source, header.collection == current.collection,
            header.snapshot_id == current.snapshot_id,
        )).where(*filters).order_by(current.source, current.collection, entry.group_id).offset((page - 1) * page_size).limit(page_size)
        return self.session.execute(query).all(), total or 0

    def group_watermark(self, source: str, collection: str):
        maximum = self.session.scalar(select(GroupSnapshot).where(
            GroupSnapshot.source == source, GroupSnapshot.collection == collection,
        ).order_by(GroupSnapshot.sequence.desc()).limit(1))
        current = self.session.get(GroupSnapshotCurrent, (source, collection))
        return maximum, current

    def snapshot_status(self, source: str, collection: str, sequence: int):
        header = self.session.scalar(select(GroupSnapshot).where(
            GroupSnapshot.source == source, GroupSnapshot.collection == collection, GroupSnapshot.sequence == sequence,
        ))
        if header is None:
            return None, []
        parts = self.session.scalars(select(GroupSnapshotPart).where(
            GroupSnapshotPart.source == source, GroupSnapshotPart.collection == collection,
            GroupSnapshotPart.snapshot_id == header.snapshot_id,
        ).order_by(GroupSnapshotPart.part_index)).all()
        return header, parts
