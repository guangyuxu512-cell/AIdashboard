"""Small, closed report contract; credentials and task payloads are forbidden."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class WatchdogItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")
    kind: Literal["process", "task_app", "rpa", "worker", "sourcing", "bit", "service", "plugin"]
    state: Literal["running", "busy", "offline", "network_error", "starting", "disabled", "uncertain", "error", "paused", "unconfigured"]


class WatchdogReport(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: str = Field(min_length=1, max_length=32, pattern=r"^[0-9A-Za-z.+-]+$")
    items: list[WatchdogItem] = Field(max_length=100)

    @model_validator(mode="after")
    def unique_items(self):
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("duplicate watchdog item")
        return self


class WatchdogOverview(BaseModel):
    device_id: UUID
    device_name: str
    device_enabled: bool
    connection_status: Literal["online", "offline", "not_configured"]
    version: str | None = None
    last_seen_at: datetime | None = None
    items: list[WatchdogItem] = Field(default_factory=list)
