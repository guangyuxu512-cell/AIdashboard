"""Read-only business overview projections over the reporting store."""
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import Integer, and_, case, cast, extract, func, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.modules.reporting.exceptions import ReportingCursorInvalid
from app.modules.reporting.models import LedgerDaily, ReportingEvent, ReportingWorkCurrent
from app.modules.reporting.pagination import decode_cursor, encode_cursor
from app.modules.reporting.schemas import (
    LISTING_PROGRESS, LISTING_SOURCE, LISTING_TASK_PREFIX, Contract, ListingProgressDetail, StoredTime,
)
from app.modules.reporting.system_activity import SystemActivityRead, read_system_activity
from app.modules.reporting.snapshot_models import (
    GroupSnapshot, GroupSnapshotCurrent, GroupSnapshotEntry,
)

OverviewRange = Literal["today", "week", "month"]
OPERATIONS, LIBRARY, LISTING = "operations-center", "product-library", LISTING_SOURCE
SOURCES = (OPERATIONS, LIBRARY, LISTING)
OPERATIONS_ACTIONS = {
    "candidate.created": "candidates",
    "collection.saved": "collected",
    "sourcing.ready": "sourced",
    "product.transferred": "transferred",
}
LISTING_ACTIONS = {
    "listing.published": "published",
    "listing.warehouse_saved": "warehouse",
    "listing.draft_saved": "draft",
    "listing.publish_failed": "failed",
    "listing.warehouse_failed": "failed",
    "listing.draft_failed": "failed",
    "listing.run": "pending",
}
BUSINESS_TIMEZONE = ZoneInfo("Asia/Shanghai")
LISTING_WAIT_TTL = timedelta(seconds=60)
ListingOutcome = Literal["published", "warehouse", "draft", "pending", "failed"]


class OverviewGroups(Contract):
    source: str
    collection: str
    snapshot_id: str
    observed_at: StoredTime
    completed_at: StoredTime
    group_count: int
    product_count: int


class OverviewListingCounts(Contract):
    published: int = 0
    warehouse: int = 0
    draft: int = 0
    pending: int = 0
    failed: int = 0


class OverviewListingProgress(Contract):
    status: Literal["working", "waiting", "paused", "unknown"]
    completed_count: int
    total_count: int
    task_count: int
    lease_until: datetime | None = None


class OverviewListingShopProgress(Contract):
    id: str
    name: str | None = None
    progress: OverviewListingProgress | None = None


class OverviewListingShop(OverviewListingShopProgress, OverviewListingCounts):
    pass


class OverviewListingProgressRead(Contract):
    generated_at: datetime
    shops: list[OverviewListingShopProgress]


class OverviewEvent(Contract):
    id: str
    source: str
    action: str | None
    status: str
    accepted_at: StoredTime
    product_id: str
    shop_id: str | None
    group_id: str | None
    product_library_id: str | None
    platform_product_id: str | None
    platform_shop_id: str | None
    reason_code: str | None


class OverviewListingResults(Contract):
    items: list[OverviewEvent]
    next_cursor: str | None


class FlowRead(SystemActivityRead):
    groups: list[OverviewGroups]


class OverviewRead(Contract):
    logs_enabled: bool = False
    start_date: date
    end_date: date
    generated_at: datetime
    operations: dict[str, int] | None
    library: dict[str, int] | None
    listing: OverviewListingCounts | None
    listing_shops: list[OverviewListingShop]
    groups: list[OverviewGroups]
    recent: list[OverviewEvent]
    buckets: dict[str, list[int]]
    verified_promotions: int | None


def _start_date(day: date, period: OverviewRange) -> date:
    if period == "week":
        return day - timedelta(days=6)
    return day.replace(day=1) if period == "month" else day


def _received(session: Session, source: str) -> bool:
    event = ReportingEvent
    types = ("item.result", "work.status") if source == LISTING else ("item.result",)
    return session.scalar(select(event.event_id).where(
        event.source == source, event.event_type.in_(types),
    ).order_by(event.occurred_at.desc(), event.event_id.desc()).limit(1)) is not None


def _bucket(stamp, start, seconds):
    # Keep the raw timestamp range in WHERE. Only bucket the deduplicated result.
    return cast(func.floor((extract("epoch", stamp) - int(start.timestamp())) / seconds), Integer)


def _product_counts(session: Session, start: datetime, end: datetime, seconds: int, buckets):
    event = ReportingEvent
    action = event.payload["action"].as_string()
    base = (event.event_type == "item.result", event.occurred_at >= start, event.occurred_at < end)
    operations = dict.fromkeys(OPERATIONS_ACTIONS.values(), 0) if _received(session, OPERATIONS) else None
    library = dict.fromkeys(("completed", "failed"), 0) if _received(session, LIBRARY) else None
    if operations is not None:
        first = select(action.label("action"), func.min(event.occurred_at).label("at")).where(
            *base, event.source == OPERATIONS, event.status == "completed", action.in_(OPERATIONS_ACTIONS),
        ).group_by(action, event.subject_id).subquery()
        slot = _bucket(first.c.at, start, seconds).label("slot")
        for key, index, count in session.execute(select(first.c.action, slot, func.count()).group_by(
                first.c.action, "slot")):
            name = OPERATIONS_ACTIONS[key]
            operations[name] += count
            buckets[name][index] += count
    if library is not None:
        rows = session.execute(select(event.status, func.count(func.distinct(event.subject_id))).where(
            *base, event.source == LIBRARY, event.status.in_(library),
        ).group_by(event.status))
        library.update(dict(rows.all()))
    return operations, library


def _listing_outcomes(start: datetime, end: datetime):
    """Select one outcome per library product and shop before filtering or paging."""
    event, current = ReportingEvent, ReportingWorkCurrent
    action = event.payload["action"].as_string()
    shop = event.payload["shopId"].as_string()
    library = event.payload["detail"]["libraryBase"].as_string()
    result_actions = tuple(key for key in LISTING_ACTIONS if key != "listing.run")
    # A retry replaces the outcome for the same library product and shop.
    # A pending attempt must still be the latest work state at read time.
    ranked = select(event.event_id, event.occurred_at, shop.label("shop"),
                    case(LISTING_ACTIONS, value=action).label("outcome"), func.row_number().over(
        partition_by=(library, event.subject_id, shop),
        order_by=(event.occurred_at.desc(), event.accepted_at.desc(), event.event_id.desc()),
    ).label("rank")).where(
        event.source == LISTING, event.subject_type == "product", shop.is_not(None),
        event.occurred_at >= start, event.occurred_at < end,
        or_(
            and_(event.event_type == "item.result", action.in_(result_actions)),
            and_(event.event_type == "work.status", action == "listing.run", event.status == "paused",
                 select(current.task_id).where(
                     current.source == event.source, current.task_id == event.task_id,
                     current.event_id == event.event_id,
                 ).exists()),
        ),
    ).subquery()
    return select(ranked).where(ranked.c.rank == 1).cte("listing_outcomes")


def read_listing_results(session: Session, start: datetime, end: datetime, *, result: ListingOutcome | None,
                         shop_id: str | None, cursor: str | None, page_size: int) -> OverviewListingResults:
    latest = _listing_outcomes(start.astimezone(UTC), end.astimezone(UTC))
    event = ReportingEvent
    query = select(event).join(latest, event.event_id == latest.c.event_id).where(event.source == LISTING)
    if result is not None:
        query = query.where(latest.c.outcome == result)
    if shop_id is not None:
        query = query.where(latest.c.shop == shop_id)
    if cursor:
        when, source, event_id = decode_cursor(cursor)
        if source != LISTING:
            raise ReportingCursorInvalid()
        query = query.where(or_(event.occurred_at < when,
                                and_(event.occurred_at == when, event.event_id < event_id)))
    rows = session.scalars(query.order_by(event.occurred_at.desc(), event.event_id.desc()).limit(page_size + 1)).all()
    return OverviewListingResults(items=[overview_event(row) for row in rows[:page_size]],
                                  next_cursor=encode_cursor(rows[page_size - 1]) if len(rows) > page_size else None)


def _listing_counts(session: Session, start: datetime, end: datetime, today_start: datetime, seconds, buckets):
    if not _received(session, LISTING):
        return None, []
    latest = _listing_outcomes(start, end).c
    # All periods end now. The last result in the period is also the last
    # result today if it falls after Beijing midnight. Rank just once.
    slot = _bucket(latest.occurred_at, start, seconds).label("slot")
    rows = session.execute(select(
        latest.shop, latest.outcome, slot, func.count(), func.count().filter(latest.occurred_at >= today_start),
    ).group_by(latest.shop, latest.outcome, "slot").order_by(latest.shop))
    total = OverviewListingCounts()
    shops: dict[str, OverviewListingShop] = {}
    for shop_id, key, index, count, today_count in rows:
        buckets[key][index] += count
        setattr(total, key, getattr(total, key) + count)
        if today_count:
            card = shops.setdefault(shop_id, OverviewListingShop(id=shop_id))
            setattr(card, key, getattr(card, key) + today_count)
    for batch in read_listing_progress(session, now=end).shops:
        card = shops.setdefault(batch.id, OverviewListingShop(id=batch.id))
        card.name, card.progress = batch.name, batch.progress
    _attach_listing_names(session, end, shops)
    return total, list(shops.values())


def read_listing_progress(session: Session, *, now: datetime | None = None) -> OverviewListingProgressRead:
    end = now or datetime.now(UTC)
    event, current = ReportingEvent, ReportingWorkCurrent
    # A correction to an old task can be newer than the last completed batch.
    # Use the indexed first observation of that task, including before the 24 h window.
    first = aliased(ReportingEvent)
    started = select(func.min(first.occurred_at)).where(
        first.source == current.source, first.event_type == "work.status", first.task_id == current.task_id,
    ).correlate(current).scalar_subquery()
    rows = session.execute(
        select(event.payload, event.status, current.occurred_at).select_from(current)
        .join(event, and_(current.source == event.source, current.event_id == event.event_id))
        .where(
            current.source == LISTING, current.group_id.is_(None),
            current.task_id.startswith(LISTING_TASK_PREFIX),
            current.occurred_at >= end - timedelta(days=1), current.occurred_at <= end,
            event.subject_type == "listing_task", event.payload["action"].as_string() == LISTING_PROGRESS,
        ).order_by(started.desc(), current.occurred_at.desc(), current.event_id.desc())
    )
    shops: dict[str, OverviewListingShopProgress] = {}
    active: dict[str, dict[str, list[tuple[ListingProgressDetail, datetime]]]] = {}
    for payload, status, occurred in rows:
        shop_id = payload.get("shopId")
        if not isinstance(shop_id, str) or not shop_id:
            continue
        try:
            detail = ListingProgressDetail.model_validate(payload.get("detail"))
        except ValidationError:
            continue
        newest = shop_id not in shops
        shop = shops.setdefault(shop_id, OverviewListingShopProgress(id=shop_id))
        if shop.name is None and detail.shop_name:
            shop.name = detail.shop_name
        deadline = detail.lease_until
        if status == "waiting":
            if occurred.tzinfo is None:
                occurred = occurred.replace(tzinfo=UTC)
            deadline = occurred + LISTING_WAIT_TTL
        if status in {"working", "waiting"} and deadline is not None and deadline > end:
            active.setdefault(shop_id, {}).setdefault(status, []).append((detail, deadline))
        elif newest and status not in {"completed", "failed"}:
            shop.progress = OverviewListingProgress(
                status="paused" if status == "paused" else "unknown", task_count=1,
                completed_count=detail.completed_count, total_count=detail.total_count,
            )

    for shop_id, states in active.items():
        status = "working" if "working" in states else "waiting"
        selected = states[status]
        shops[shop_id].progress = OverviewListingProgress(
            status=status,
            completed_count=sum(job.completed_count for job, _ in selected),
            total_count=sum(job.total_count for job, _ in selected), task_count=len(selected),
            lease_until=max(deadline for _, deadline in selected),
        )
    return OverviewListingProgressRead(generated_at=end, shops=list(shops.values()))


def _attach_listing_names(session: Session, end: datetime, shops: dict[str, OverviewListingShop]):
    unnamed = [shop_id for shop_id, shop in shops.items() if shop.name is None]
    if not unnamed:
        return
    event = ReportingEvent
    action = event.payload["action"].as_string()
    shop_id = event.payload["shopId"].as_string()
    name = event.payload["detail"]["shopName"].as_string()
    # A nameless heartbeat can replace the live batch state. Keep its most recent known name by sequence.
    last_named_by_task = select(
        shop_id.label("shop"), name.label("name"), event.occurred_at, event.accepted_at, event.event_id,
        func.row_number().over(
            partition_by=(shop_id, event.subject_type, func.coalesce(event.task_id, event.event_id)),
            order_by=(event.state_sequence.desc().nulls_last(), event.occurred_at.desc(), event.event_id.desc()),
        ).label("rank"),
    ).where(
        event.source == LISTING, event.event_type.in_(("item.result", "work.status")),
        or_(and_(event.subject_type == "product", action.in_(LISTING_ACTIONS)),
            and_(event.subject_type == "listing_task", action == LISTING_PROGRESS)),
        event.occurred_at <= end, shop_id.in_(unnamed),
        name.is_not(None), func.length(func.trim(name)).between(1, 200),
    ).subquery()
    named = last_named_by_task.c
    ranked = select(named.shop, named.name, func.row_number().over(
        partition_by=named.shop, order_by=(named.occurred_at.desc(), named.accepted_at.desc(), named.event_id.desc()),
    ).label("rank")).where(named.rank == 1).subquery()
    for shop_key, shop_name in session.execute(select(ranked.c.shop, ranked.c.name).where(ranked.c.rank == 1)):
        shops[shop_key].name = shop_name.strip()


def _group_counts(session: Session) -> list[OverviewGroups]:
    current, header, entry = GroupSnapshotCurrent, GroupSnapshot, GroupSnapshotEntry
    rows = session.execute(select(
        header.source, header.collection, header.snapshot_id, header.occurred_at,
        header.completed_at, header.entry_count, func.coalesce(func.sum(entry.product_count), 0),
    ).select_from(current).join(header, and_(
        current.source == header.source, current.collection == header.collection,
        current.snapshot_id == header.snapshot_id,
    )).outerjoin(entry, and_(
        current.source == entry.source, current.collection == entry.collection,
        current.snapshot_id == entry.snapshot_id,
    )).where(or_(
        and_(header.source == OPERATIONS, header.collection == "candidate-groups"),
        and_(header.source == LIBRARY, header.collection == "product-groups"),
    )).group_by(
        header.source, header.collection, header.snapshot_id, header.occurred_at,
        header.completed_at, header.entry_count,
    ).order_by(header.source))
    return [OverviewGroups(
        source=source, collection=collection, snapshot_id=snapshot, observed_at=observed,
        completed_at=completed, group_count=count, product_count=int(products),
    ) for source, collection, snapshot, observed, completed, count, products in rows]


def _recent_results(session: Session, start: datetime, end: datetime) -> list[OverviewEvent]:
    event = ReportingEvent
    # Each source has a (source, occurred_at, event_id) range index. Rank
    # narrow keys, then fetch at most 16 full payloads across all sources.
    branches = []
    for source in SOURCES:
        keys = select(event.source, event.event_id, event.accepted_at).where(
            event.source == source, event.event_type == "item.result",
            event.occurred_at >= start, event.occurred_at < end,
        ).order_by(event.accepted_at.desc(), event.event_id).limit(16).subquery()
        branches.append(select(keys))
    recent = union_all(*branches).subquery()
    winners = select(recent).order_by(
        recent.c.accepted_at.desc(), recent.c.source, recent.c.event_id,
    ).limit(16).subquery()
    rows = session.scalars(select(event).join(winners, and_(
        event.source == winners.c.source, event.event_id == winners.c.event_id,
    )).order_by(winners.c.accepted_at.desc(), winners.c.source, winners.c.event_id))
    return [overview_event(row) for row in rows]


def overview_event(row: ReportingEvent) -> OverviewEvent:
    detail = row.payload.get("detail") or {}

    def field(key: str) -> str | None:
        value = detail.get(key)
        return value if isinstance(value, str) and len(value) <= 200 else None

    return OverviewEvent(
        id=row.event_id, source=row.source, action=row.payload.get("action"), status=row.status,
        accepted_at=row.accepted_at, product_id=row.subject_id, shop_id=row.payload.get("shopId"),
        group_id=row.group_id, product_library_id=field("productLibraryId"),
        platform_product_id=field("platformProductId"), platform_shop_id=field("platformShopId"),
        reason_code=field("reasonCode"),
    )


def read_flow(session: Session, *, now: datetime | None = None) -> FlowRead:
    now = now or datetime.now(UTC)
    activity = read_system_activity(session, now=now, since=now - timedelta(hours=1))
    return FlowRead(generated_at=now, items=activity.items, groups=_group_counts(session))


def _verified_promotions(session: Session, first_day: date, today: date) -> int | None:
    # The daily ledger contains no shop key. Only report confirmed outcomes across all shops.
    daily = LedgerDaily
    return session.scalar(select(func.sum(daily.count)).where(
        daily.source == OPERATIONS, daily.day.between(first_day, today), daily.kind == "promotion",
        daily.state == "completed", daily.outcome == "verified",
    ))


def read_overview(session: Session, period: OverviewRange, *, now: datetime | None = None) -> OverviewRead:
    end = now or datetime.now(UTC)
    today = end.astimezone(BUSINESS_TIMEZONE).date()
    first_day = _start_date(today, period)
    start = datetime.combine(first_day, time.min, tzinfo=BUSINESS_TIMEZONE).astimezone(UTC)
    seconds = 3600 if period == "today" else 86400
    length = int((end - start).total_seconds() // seconds) + 1
    buckets = {key: [0] * length for key in (*OPERATIONS_ACTIONS.values(), *LISTING_ACTIONS.values())}
    operations, library = _product_counts(session, start, end, seconds, buckets)
    today_start = datetime.combine(today, time.min, tzinfo=BUSINESS_TIMEZONE).astimezone(UTC)
    listing, shops = _listing_counts(session, start, end, today_start, seconds, buckets)
    return OverviewRead(
        start_date=first_day, end_date=today, generated_at=end, operations=operations, library=library,
        listing=listing, listing_shops=shops,
        groups=_group_counts(session), recent=_recent_results(session, start, end),
        buckets=buckets, verified_promotions=_verified_promotions(session, first_day, today),
    )
