"""Internal read-only Operations contract. Do not proxy arbitrary paths, headers or response bodies."""
from datetime import date
from typing import Literal
from uuid import UUID

import httpx
from pydantic import Field, ValidationError

from app.core.config import Settings
from app.modules.schedules.operations_service import _origin
from .schemas import Contract


class OpenGroup(Contract):
    kind: str
    state: Literal['pending', 'running', 'retry', 'review']
    step: str
    reason: str | None
    count: int = Field(gt=0)
    oldest_task_id: UUID
    oldest_progress_at: int


class OpenLedger(Contract):
    open_count: int = Field(ge=0)
    groups: list[OpenGroup]


class Transition(Contract):
    at: int | None
    seq: int | None
    step: str | None
    state: str | None
    reason: str | None


class LedgerRow(Contract):
    ledger_task_id: UUID
    batch_id: UUID | None
    kind: str
    origin: str
    source: str
    group_id: str | None
    shop_id: str | None
    object_type: str
    object_id: str
    state: Literal['pending', 'running', 'retry', 'review', 'completed', 'failed']
    step: str
    reason: str | None
    result_type: str | None
    outcome: str | None
    sequence: int
    retries: int
    window: int | None
    created_at: int
    last_progress_at: int | None
    finished_at: int | None
    closed_at: int | None
    lease_until: int | None
    history: list[Transition] | None


class LedgerPage(Contract):
    schema_version: Literal['1.0']
    as_of: int
    items: list[LedgerRow]
    next_cursor: str | None


class Schedule(Contract):
    schedule_id: UUID
    strategy_id: UUID
    strategy_enabled: bool
    next_run_at: int | None


class ShopChange(Contract):
    from_shop_id: str
    to_shop_id: str
    reason: str
    operation: str
    platform_code: str | int | None
    source_query_id: str | None
    changed_at: int


class Occurrence(Contract):
    schedule_id: UUID
    scheduled_for: int
    run_id: UUID | None
    state: str
    updated_at: int | None
    error_code: str | None
    writeback_state: str | None
    written: int | None
    duplicates: int | None
    writeback_failed: int | None
    writeback_error: str | None
    shop_changes: list[ShopChange]


class Selection(Contract):
    scheduler_enabled: bool
    enabled_count: int
    due_count: int
    plans: list[Schedule]
    counts: dict[str, int]
    runs: list[Occurrence]


class Queue(Contract):
    kind: str
    state: str
    count: int
    oldest_at: int


class Slot(Contract):
    slot: int
    shop_id: str
    state: Literal['ready', 'no_product', 'cooldown', 'busy']
    cooldown_until: int | None


class ImageSearch(Contract):
    status: Literal['live', 'configured', 'unknown', 'not_configured', 'invalid_config', 'stale']
    observed_at: int | None
    slots: list[Slot] | None


class OperationsRead(Contract):
    schema_version: Literal['1.0']
    as_of: int
    day: date
    ledger: OpenLedger
    selection: Selection
    queues: list[Queue]
    image_search: ImageSearch


class ReadFailure(Exception):
    """Only fixed reason codes cross the public boundary."""


class OperationsInspection:
    def __init__(self, settings: Settings, *, transport=None):
        self.settings = settings
        self.transport = transport

    def _get(self, suffix, params, model):
        token = self.settings.operations_inspection_token
        try:
            origin = _origin(self.settings.operations_selection_origin)
        except ValueError:
            raise ReadFailure('not_configured') from None
        if not token or not token.get_secret_value():
            raise ReadFailure('not_configured')
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=5, transport=self.transport) as client:
                result = client.get(origin + '/api/v1/reporting/inspection' + suffix,
                    params={k: str(v) for k, v in params.items() if v is not None},
                    headers={'Authorization': 'Bearer ' + token.get_secret_value()})
            if result.status_code in (401, 403):
                raise ReadFailure('forbidden')
            if result.status_code != 200:
                raise ReadFailure('unavailable')
            return model.model_validate_json(result.content)
        except httpx.TimeoutException:
            raise ReadFailure('timeout') from None
        except (httpx.HTTPError, UnicodeError, ValidationError):
            raise ReadFailure('invalid_response') from None

    def overview(self, day: date) -> OperationsRead:
        result = self._get('', {'day': day}, OperationsRead)
        if (result.day != day or result.ledger.open_count != sum(x.count for x in result.ledger.groups)
                or result.selection.enabled_count != len(result.selection.plans)
                or sum(result.selection.counts.values()) != len(result.selection.runs)):
            raise ReadFailure('inconsistent')
        return result

    def ledger(self, **params) -> LedgerPage:
        result = self._get('/ledger', params, LedgerPage)
        task_id = params.get('ledgerTaskId')
        if task_id and any(row.ledger_task_id != task_id for row in result.items):
            raise ReadFailure('inconsistent')
        return result
