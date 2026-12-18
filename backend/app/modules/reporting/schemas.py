import json
import re
from datetime import UTC, date, datetime
from uuid import UUID
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator, model_validator
from pydantic.alias_generators import to_camel


class Contract(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class Subject(Contract):
    type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9._-]*$")
    id: str = Field(min_length=1, max_length=200)
    external_id: str | None = Field(default=None, max_length=200)


class Group(Contract):
    id: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=200)


class Actor(Contract):
    id: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=200)


class SnapshotGroup(Contract):
    id: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    product_count: int = Field(strict=True, ge=0, le=9223372036854775807)


class GroupSnapshotDetail(Contract):
    snapshot_id: str = Field(min_length=1, max_length=128)
    snapshot_sequence: int = Field(strict=True, ge=1, le=9223372036854775807)
    part_index: int = Field(strict=True, ge=0)
    part_count: int = Field(strict=True, ge=1, le=10000)
    groups: list[SnapshotGroup] = Field(max_length=50)

    @model_validator(mode="after")
    def validate_parts(self):
        if self.part_index >= self.part_count:
            raise ValueError("partIndex must be less than partCount")
        if len({g.id for g in self.groups}) != len(self.groups):
            raise ValueError("duplicate group ID in snapshot part")
        return self


LISTING_SOURCE = "listing-tool"
LISTING_PROGRESS = "listing.progress"
LISTING_TASK_PREFIX = "listing-batch:"
ListingShopName = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=200)]


class ListingProgressDetail(Contract):
    shop_name: ListingShopName | None = None
    completed_count: int = Field(strict=True, ge=0, le=2147483647)
    total_count: int = Field(strict=True, ge=0, le=2147483647)
    state_sequence: int = Field(strict=True, ge=1, le=9223372036854775807)
    lease_until: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_counts(self):
        if self.completed_count > self.total_count:
            raise ValueError("listing completedCount cannot exceed totalCount")
        return self


_SENSITIVE_KEY = re.compile(r"(?:token|password|passwd|cookie|session|secret|credential|authorization|api.?key)", re.I)


def _check_detail(value: Any) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if not isinstance(key, str) or _SENSITIVE_KEY.search(key):
                raise ValueError("sensitive detail fields are not accepted")
            _check_detail(nested)
    elif isinstance(value, list):
        for nested in value:
            _check_detail(nested)


class EventCreate(Contract):
    schema_version: Literal["1.0"]
    event_id: str = Field(min_length=1, max_length=128)
    event_type: Literal["actor.status", "group.status", "work.status", "item.result", "item.routing", "group.snapshot"]
    source: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    occurred_at: AwareDatetime
    subject: Subject
    group: Group | None = None
    action: str | None = Field(default=None, max_length=128, pattern=r"^[a-z][a-z0-9._-]*$")
    shop_id: str | None = Field(default=None, max_length=200)
    task_id: str | None = Field(default=None, max_length=200)
    attempt_id: str | None = Field(default=None, max_length=200)
    actor: Actor | None = None
    status: Literal["working", "waiting", "idle", "offline", "unknown", "observed", "completed", "failed", "paused"]
    detail: dict[str, Any] = Field(default_factory=dict)

    @field_validator("detail")
    @classmethod
    def validate_detail(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode("utf-8")) > 16384:
                raise ValueError("detail too large")
            _check_detail(value)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("invalid or sensitive detail") from exc
        return value

    @model_validator(mode="after")
    def validate_semantics(self):
        if self.action == LISTING_PROGRESS or (
            self.source == LISTING_SOURCE and self.task_id and self.task_id.startswith(LISTING_TASK_PREFIX)
        ):
            if (self.source != LISTING_SOURCE or self.event_type != "work.status" or self.action != LISTING_PROGRESS
                    or self.subject.type != "listing_task" or self.subject.id != self.task_id or self.group is not None
                    or not self.task_id or not re.fullmatch(r"listing-batch:[0-9a-f]{64}", self.task_id)
                    or not self.shop_id or not re.fullmatch(r"jst:[a-zA-Z0-9_.-]{1,196}", self.shop_id)):
                raise ValueError("listing.progress requires a listing batch and its actual shopId")
            progress = ListingProgressDetail.model_validate(self.detail)
            if self.status == "working":
                if progress.lease_until is None or not 30 <= (progress.lease_until - self.occurred_at).total_seconds() <= 3600:
                    raise ValueError("working listing progress requires a 30–3600 second lease")
            elif "leaseUntil" in self.detail:
                raise ValueError("only working listing progress carries a lease")
        if self.event_type == "work.status" and not self.task_id:
            raise ValueError("work.status requires taskId")
        if self.event_type == "work.status" and self.status not in {"working", "waiting", "completed", "failed", "paused"}:
            raise ValueError("invalid work status")
        if self.event_type == "actor.status" and (
            self.subject.type != "actor" or self.actor is None or self.actor.id != self.subject.id
        ):
            raise ValueError("actor.status requires matching actor identity")
        if self.event_type == "actor.status" and self.status not in {
            "working", "waiting", "idle", "offline", "unknown", "completed", "failed", "paused"
        }:
            raise ValueError("invalid actor status")
        if self.event_type == "group.status":
            if (self.subject.type != "group" or self.group is None or not self.group.id
                    or self.subject.id != self.group.id or self.actor is None):
                raise ValueError("group.status requires matching group and explicit actor")
            if self.status not in {"working", "waiting", "idle", "offline", "unknown", "completed", "failed", "paused"}:
                raise ValueError("invalid group actor status")
            if "stateSequence" not in self.detail or "leaseUntil" not in self.detail:
                raise ValueError("group.status requires stateSequence and leaseUntil")
        if self.event_type == "group.snapshot":
            if self.subject.type != "group_collection" or self.status != "observed":
                raise ValueError("invalid group snapshot subject or status")
            GroupSnapshotDetail.model_validate(self.detail)
        if "stateSequence" in self.detail:
            sequence = self.detail["stateSequence"]
            if self.event_type not in {"work.status", "actor.status", "group.status"} or type(sequence) is not int or not 1 <= sequence <= 9223372036854775807:
                raise ValueError("invalid stateSequence")
        if "leaseUntil" in self.detail:
            if self.event_type not in {"work.status", "actor.status", "group.status"} or not isinstance(self.detail["leaseUntil"], str):
                raise ValueError("leaseUntil applies only to status events")
            lease_until = TypeAdapter(AwareDatetime).validate_python(self.detail["leaseUntil"])
            if self.event_type == "group.status" and not 30 <= (lease_until - self.occurred_at).total_seconds() <= 3600:
                raise ValueError("group.status lease must be between 30 and 3600 seconds")
        if self.event_type == "item.result" and self.status not in {"completed", "failed", "paused"}:
            raise ValueError("invalid item result status")
        if self.event_type == "item.routing" and self.status not in {"completed", "failed"}:
            raise ValueError("invalid routing status")
        if self.event_type == "item.routing" and self.status == "failed" and self.detail.get("targetGroupId") is not None:
            raise ValueError("failed routing cannot claim a confirmed target group")
        return self


class Receipt(Contract):
    event_id: str
    accepted_at: datetime
    duplicate: bool


class EventRead(Contract):
    event: EventCreate
    accepted_at: datetime
    producer_token_id: str | None = None

    @field_validator("accepted_at")
    @classmethod
    def accepted_at_has_timezone(cls, value: datetime) -> datetime:
        # SQLite's CURRENT_TIMESTAMP is UTC but drops tzinfo on read. Without
        # an offset, browsers would interpret that timestamp in local time.
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class EventPage(Contract):
    items: list[EventRead]
    total: int
    page: int
    page_size: int
    next_cursor: str | None = None


class WorkEventRead(EventRead):
    lease_state: Literal["active", "expired", "unknown", "not_applicable"]


class WorkPage(Contract):
    items: list[WorkEventRead]
    total: int
    page: int
    page_size: int


class SummaryItem(Contract):
    source: str
    group_id: str | None
    action: str | None
    shop_id: str | None
    subject_type: str
    status: str
    distinct_subjects: int
    results: int


class DailySummary(Contract):
    date: str
    timezone: str = "Asia/Shanghai"
    items: list[SummaryItem]
    total: int
    page: int
    page_size: int


class SourceTokenRead(Contract):
    source: str
    token_id: str
    created_at: datetime


class SourceAuditRead(Contract):
    audit_id: str
    source: str
    token_id: str
    actor_user_id: str
    action: str
    created_at: datetime


class GroupCollectionRead(Contract):
    source: str
    collection: str
    snapshot_id: str
    snapshot_sequence: int
    observed_at: datetime
    completed_at: datetime
    group_count: int


class GroupCollectionPage(Contract):
    items: list[GroupCollectionRead]
    total: int
    page: int
    page_size: int


class GroupSnapshotRead(Contract):
    source: str
    collection: str
    id: str
    name: str | None
    product_count: int
    snapshot_id: str
    observed_at: datetime


class GroupSnapshotPage(Contract):
    items: list[GroupSnapshotRead]
    total: int
    page: int
    page_size: int


class SnapshotWatermark(Contract):
    source: str
    collection: str
    max_snapshot_sequence: int | None
    max_snapshot_id: str | None
    current_snapshot_sequence: int | None
    current_snapshot_id: str | None


class ReceivedSnapshotPart(Contract):
    part_index: int
    event_id: str


class SnapshotStatus(Contract):
    source: str
    collection: str
    snapshot_id: str
    snapshot_sequence: int
    occurred_at: datetime
    part_count: int
    received_parts: list[ReceivedSnapshotPart]
    completed: bool
    group_count: int


class LedgerDayItem(Contract):
    kind: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    state: Literal["completed", "failed"]
    result_type: Literal["executed", "reused", "business"]
    reason: Literal["expired", "verify", "network", "missing_data", "rule", "rejected",
                    "unconfirmed", "conflict", "system"] | None
    outcome: str = Field(pattern=r"^[a-z][a-z_]{0,31}$")
    count: int = Field(strict=True, ge=1)


class LedgerDayDelta(LedgerDayItem):
    schema_version: Literal["1.0"]
    event_id: UUID
    source: Literal["operations-center"]
    action: Literal["ledger.daily"]
    day: date = Field(alias="date")
    count: int = Field(strict=True, ge=1, le=500)

    @model_validator(mode="after")
    def check_reason(self):
        if (self.state == "failed") != bool(self.reason):
            raise ValueError("failed tasks need a reason")
        return self
