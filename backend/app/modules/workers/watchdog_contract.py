"""Small, closed report contract; credentials and task payloads are forbidden."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class WatchdogItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")
    kind: Literal["process", "task_app", "rpa", "worker", "sourcing", "bit", "service", "plugin", "listing", "listing_window"]
    state: Literal["running", "busy", "offline", "network_error", "starting", "disabled", "uncertain", "error", "paused", "unconfigured", "valid", "expired", "needs_verification", "unknown"]
    observed_at: AwareDatetime | None = None
    process_state: Literal["running", "busy", "offline", "diagnostic", "starting", "error"] | None = None

    @model_validator(mode="after")
    def window_state(self):
        window_states = {"valid", "expired", "needs_verification", "unknown"}
        if self.kind == "listing_window":
            if self.state not in window_states or (self.state != "unknown" and self.observed_at is None):
                raise ValueError("invalid listing window observation")
        elif self.state in window_states or self.observed_at is not None:
            raise ValueError("session observations apply only to listing windows")
        if self.process_state is not None and (self.kind not in {"listing", "task_app"} or self.state != "uncertain"):
            raise ValueError("process detail applies only to uncertain listing status")
        return self


class WatchdogReport(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: str = Field(min_length=1, max_length=32, pattern=r"^[0-9A-Za-z.+-]+$")
    sequence: int | None = Field(default=None, strict=True, gt=0, le=2**63 - 1)
    items: list[WatchdogItem] = Field(max_length=1000)

    @model_validator(mode="after")
    def unique_items(self):
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("duplicate watchdog item")
        if sum(item.kind != "listing_window" for item in self.items) > 100:
            raise ValueError("too many monitored programs")
        return self


class WatchdogOverview(BaseModel):
    device_id: UUID
    device_name: str
    device_enabled: bool
    connection_status: Literal["online", "offline", "not_configured"]
    version: str | None = None
    last_seen_at: datetime | None = None
    items: list[WatchdogItem] = Field(default_factory=list)
