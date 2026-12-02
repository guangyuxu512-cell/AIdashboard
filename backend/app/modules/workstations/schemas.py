"""Closed workstation report contract; browser credentials never leave the device."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.workers.precheck_contract import RpaInventoryReport


_SEMVER = (r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
           r"(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
           r"(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
           r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$")


class WorkstationRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: UUID
    app_version: str = Field(min_length=5, max_length=64, pattern=_SEMVER)


class RegistrationReceipt(BaseModel):
    device_id: UUID
    instance_id: UUID
    generation: int
    heartbeat_timeout_seconds: int


class DeviceIdentityRead(BaseModel):
    device_id: UUID
    device_enabled: bool


class WorkstationIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: UUID
    generation: int = Field(gt=0, le=2**63 - 1, strict=True)


class WorkstationCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_id: str = Field(min_length=1, max_length=200, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    version: str = Field(min_length=5, max_length=64, pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class WorkstationReport(WorkstationIdentity):
    sequence: int = Field(gt=0, le=2**63 - 1, strict=True)
    capabilities: list[WorkstationCapability] = Field(max_length=32)
    inventory: RpaInventoryReport | None = None

    @model_validator(mode="before")
    @classmethod
    def strict_inventory_booleans(cls, value):
        if not isinstance(value, dict) or not isinstance(value.get("inventory"), dict):
            return value
        inventory = value["inventory"]
        if "available" in inventory and type(inventory["available"]) is not bool:
            raise ValueError("inventory availability must be boolean")
        shops = inventory.get("shops")
        if isinstance(shops, list):
            for shop in shops:
                if isinstance(shop, dict):
                    for key in ("sessionStored", "browserOpen"):
                        if key in shop and shop[key] is not None and type(shop[key]) is not bool:
                            raise ValueError("shop flags must be boolean")
        return value

    @model_validator(mode="after")
    def unique_capabilities(self):
        if len({capability.skill_id for capability in self.capabilities}) != len(self.capabilities):
            raise ValueError("duplicate workstation capability")
        return self


class ReportReceipt(BaseModel):
    duplicate: bool
    last_seen_at: datetime


class ExecutorDeviceShop(BaseModel):
    device_id: UUID
    local_shop_id: str
    platform_shop_id: str
    shop_id: UUID
    display_name: str
    platform: Literal["douyin"]
    session_status: Literal["valid", "captured"]
    session_revision: str | None
    capability_version: str
    executor_kind: Literal["worker", "workstation"]
    executor_version: str
    instance_id: UUID | None
    generation: int | None
