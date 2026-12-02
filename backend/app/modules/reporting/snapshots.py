"""Accept ordered, complete group snapshots without treating missing parts as deletion."""
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.modules.reporting.exceptions import ReportingConflict
from app.modules.reporting.schemas import EventCreate, GroupSnapshotDetail
from app.modules.reporting.snapshot_models import GroupSnapshot, GroupSnapshotCurrent, GroupSnapshotEntry, GroupSnapshotPart


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def accept_snapshot_part(session: Session, data: EventCreate) -> None:
    if data.event_type != "group.snapshot":
        return
    detail = GroupSnapshotDetail.model_validate(data.detail)
    insert_fn = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    source, collection = data.source, data.subject.id
    snapshot = insert_fn(GroupSnapshot).values(
        source=source, collection=collection, snapshot_id=detail.snapshot_id,
        sequence=detail.snapshot_sequence, occurred_at=data.occurred_at.astimezone(UTC),
        part_count=detail.part_count, received_count=0, entry_count=0,
    ).on_conflict_do_nothing(index_elements=[GroupSnapshot.source, GroupSnapshot.collection, GroupSnapshot.snapshot_id])
    session.execute(snapshot)
    header = session.scalar(select(GroupSnapshot).where(
        GroupSnapshot.source == source, GroupSnapshot.collection == collection,
        GroupSnapshot.snapshot_id == detail.snapshot_id,
    ).with_for_update())
    if header is None or header.sequence != detail.snapshot_sequence or header.part_count != detail.part_count \
            or _utc(header.occurred_at) != data.occurred_at.astimezone(UTC) or header.completed_at is not None:
        raise ReportingConflict()
    session.add(GroupSnapshotPart(source=source, collection=collection, snapshot_id=detail.snapshot_id,
                                  part_index=detail.part_index, event_id=data.event_id))
    session.add_all([GroupSnapshotEntry(source=source, collection=collection, snapshot_id=detail.snapshot_id,
                                       group_id=group.id, name=group.name, product_count=group.product_count)
                     for group in detail.groups])
    session.flush()  # Detect duplicate part/group before considering the snapshot complete.
    header.received_count += 1
    header.entry_count += len(detail.groups)
    if header.received_count == header.part_count:
        header.completed_at = datetime.now(UTC)
        session.flush()
        current = insert_fn(GroupSnapshotCurrent).values(
            source=source, collection=collection, snapshot_id=detail.snapshot_id,
            sequence=detail.snapshot_sequence,
        )
        new = current.excluded
        session.execute(current.on_conflict_do_update(
            index_elements=[GroupSnapshotCurrent.source, GroupSnapshotCurrent.collection],
            set_={"snapshot_id": new.snapshot_id, "sequence": new.sequence},
            where=new.sequence > GroupSnapshotCurrent.sequence,
        ))
