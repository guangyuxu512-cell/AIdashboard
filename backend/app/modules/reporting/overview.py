"""Read-only business overview projections over the reporting store."""
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import and_, case, func, null, or_, select
from sqlalchemy.orm import Session, aliased

from app.modules.reporting.exceptions import ReportingCursorInvalid
from app.modules.reporting.models import ReportingEvent, ReportingWorkCurrent
from app.modules.reporting.pagination import decode_cursor, encode_cursor
from app.modules.reporting.schemas import (
    LISTING_PROGRESS, LISTING_SOURCE, LISTING_TASK_PREFIX, Contract, ListingProgressDetail,
)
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
    observed_at: datetime
    completed_at: datetime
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


class OverviewLastBatch(Contract):
    status: Literal["completed", "failed"]
    completed_count: int
    total_count: int


class OverviewListingShopProgress(Contract):
    id: str
    name: str | None = None
    progress: OverviewListingProgress | None = None
    last_batch: OverviewLastBatch | None = None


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
    accepted_at: datetime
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


class OverviewRead(Contract):
    start_date: date
    end_date: date
    generated_at: datetime
    operations: dict[str, int] | None
    library: dict[str, int] | None
    listing: OverviewListingCounts | None
    listing_products: OverviewListingCounts | None
    listing_shops: list[OverviewListingShop]
    groups: list[OverviewGroups]
    recent: list[OverviewEvent]


def _start_date(day: date, period: OverviewRange) -> date:
    if period == "week":
        return day - timedelta(days=6)
    return day.replace(day=1) if period == "month" else day


def _received(session: Session, source: str) -> bool:
    event = ReportingEvent
    types = ("item.result", "work.status") if source == LISTING else ("item.result",)
    return session.scalar(select(event.event_id).where(
        event.source == source, event.event_type.in_(types),
    ).limit(1)) is not None


def _product_counts(session: Session, start: datetime, end: datetime):
    event = ReportingEvent
    action = event.payload["action"].as_string()
    base = (event.event_type == "item.result", event.occurred_at >= start, event.occurred_at < end)
    operations = dict.fromkeys(OPERATIONS_ACTIONS.values(), 0) if _received(session, OPERATIONS) else None
    library = dict.fromkeys(("completed", "failed"), 0) if _received(session, LIBRARY) else None
    if operations is not None:
        rows = session.execute(select(action, func.count(func.distinct(event.subject_id))).where(
            *base, event.source == OPERATIONS, event.status == "completed", action.in_(OPERATIONS_ACTIONS),
        ).group_by(action))
        operations.update({OPERATIONS_ACTIONS[key]: count for key, count in rows})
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
    ranked = select(event.event_id, library.label("library"), event.subject_id, shop.label("shop"),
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


def _listing_counts(session: Session, start: datetime, end: datetime):
    if not _received(session, LISTING):
        return None, None, []
    latest = _listing_outcomes(start, end).c
    per_shop = select(latest.shop, latest.outcome, func.count()).group_by(latest.shop, latest.outcome)
    products = select(latest.library, latest.subject_id, latest.outcome).distinct().subquery()
    per_product = select(null(), products.c.outcome, func.count()).group_by(products.c.outcome)
    rows = session.execute(per_shop.union_all(per_product).order_by("shop"))
    total = OverviewListingCounts()
    distinct_products = OverviewListingCounts()
    shops: dict[str, OverviewListingShop] = {}
    for shop_id, key, count in rows:
        if shop_id is None:
            setattr(distinct_products, key, count)
            continue
        card = shops.setdefault(shop_id, OverviewListingShop(id=shop_id))
        setattr(card, key, count)
        setattr(total, key, getattr(total, key) + count)
    for batch in read_listing_progress(session, now=end).shops:
        card = shops.setdefault(batch.id, OverviewListingShop(id=batch.id))
        card.name, card.progress, card.last_batch = batch.name, batch.progress, batch.last_batch
    _attach_listing_names(session, end, shops)
    return total, distinct_products, list(shops.values())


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
        elif shop.progress is None and shop.last_batch is None:
            # Only the newest inactive batch represents an idle shop. Never infer
            # completion from the counters or translate a stopped batch into sales.
            counts = dict(completed_count=detail.completed_count, total_count=detail.total_count)
            if status in {"completed", "failed"}:
                shop.last_batch = OverviewLastBatch(status=status, **counts)
            else:
                shop.progress = OverviewListingProgress(
                    status="paused" if status == "paused" else "unknown", task_count=1, **counts,
                )

    for shop_id, states in active.items():
        status = "working" if "working" in states else "waiting"
        selected = states[status]
        shops[shop_id].last_batch = None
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
    rows = session.scalars(select(event).where(
        event.source.in_(SOURCES), event.event_type == "item.result",
        event.occurred_at >= start, event.occurred_at < end,
    ).order_by(event.accepted_at.desc(), event.source, event.event_id).limit(16))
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


def read_overview(session: Session, period: OverviewRange, *, now: datetime | None = None) -> OverviewRead:
    end = now or datetime.now(UTC)
    today = end.astimezone(BUSINESS_TIMEZONE).date()
    first_day = _start_date(today, period)
    start = datetime.combine(first_day, time.min, tzinfo=BUSINESS_TIMEZONE).astimezone(UTC)
    operations, library = _product_counts(session, start, end)
    listing, products, shops = _listing_counts(session, start, end)
    return OverviewRead(
        start_date=first_day, end_date=today, generated_at=end, operations=operations, library=library,
        listing=listing, listing_products=products, listing_shops=shops,
        groups=_group_counts(session), recent=_recent_results(session, start, end),
    )
