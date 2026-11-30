from functools import lru_cache
import os
import re
from pathlib import Path
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.local_config import get_default_local_input_paths


def _default_images_dir() -> Path:
    return get_default_local_input_paths().images_dir


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="WORKER_",
        extra="ignore",
    )

    server_url: AnyHttpUrl
    device_id: UUID
    device_token: SecretStr
    # Non-production environments must explicitly supply their own origin.
    product_precheck_origin: AnyHttpUrl | None = None
    operations_direct_origin: AnyHttpUrl | None = None
    signing_service_origin: AnyHttpUrl | None = None
    device_display_name: str | None = None
    heartbeat_interval_seconds: float = Field(default=15, ge=1, le=300)
    poll_interval_seconds: float = Field(default=3, ge=0.2, le=60)
    compass_basic_shop_interval_seconds: float = Field(default=30, ge=0.01, le=3600)
    compass_shop_max_interval_seconds: float = Field(default=60, ge=0.01, le=3600)
    compass_page_min_interval_seconds: float = Field(default=3, ge=0.01, le=3600)
    compass_page_max_interval_seconds: float = Field(default=6, ge=0.01, le=3600)
    compass_basic_device_limit: int = Field(default=5, ge=1, le=5)
    lease_renew_interval_seconds: float = Field(default=20, ge=1, le=300)
    request_timeout_seconds: float = Field(default=10, ge=1, le=60)
    runtime_root: Path = Path("runtime")
    capability_public_key_b64: str | None = None
    capability_update_interval_seconds: int = Field(default=300, ge=30, le=86400)
    base_update_interval_seconds: int = Field(default=300, ge=30, le=86400)
    base_auto_update_enabled: bool = True
    log_directory: Path = Path("logs")
    log_max_bytes: int = Field(
        default=5 * 1024 * 1024,
        ge=1024,
        le=100 * 1024 * 1024,
    )
    log_backup_count: int = Field(default=5, ge=1, le=20)
    images_dir: Path = Field(default_factory=_default_images_dir)
    provider_inventory_interval_seconds: float = Field(default=60, ge=10, le=3600)
    event_flush_interval_seconds: float = Field(default=0.4, ge=0.1, le=5)
    event_batch_size: int = Field(default=30, ge=1, le=100)
    event_buffer_capacity: int = Field(default=2_000, ge=100, le=20_000)
    event_flush_retry_count: int = Field(default=3, ge=1, le=10)
    runtime_status_path: Path = Path("runtime-status.json")

    @field_validator("product_precheck_origin")
    @classmethod
    def validate_product_origin(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is None:
            return None
        if (value.scheme != "https" or value.username or value.password or value.path not in (None, "", "/")
                or value.query or value.fragment):
            raise ValueError("product precheck origin must be an HTTPS origin")
        return value

    @field_validator('operations_direct_origin')
    @classmethod
    def validate_operations_origin(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is None:
            return None
        if (value.scheme != 'https' or value.username or value.password or value.query or value.fragment
                or value.port not in (None, 443)
                or re.fullmatch(r'(?:/[A-Za-z0-9_-]+)*/?', value.path or '') is None):
            raise ValueError('operations origin must be a safe HTTPS service path')
        return value

    @field_validator('signing_service_origin')
    @classmethod
    def validate_signing_origin(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is None:
            return None
        if (value.scheme != 'https' or value.username or value.password or value.query or value.fragment
                or value.port not in (None, 443)
                or re.fullmatch(r'(?:/[A-Za-z0-9_-]+)*/?', value.path or '') is None):
            raise ValueError('signing origin must be a safe HTTPS service path')
        return value


@lru_cache
def get_settings() -> WorkerSettings:
    required_environment = (
        "WORKER_SERVER_URL",
        "WORKER_DEVICE_ID",
        "WORKER_DEVICE_TOKEN",
    )
    if all(os.environ.get(name) for name in required_environment):
        return WorkerSettings()  # type: ignore[call-arg]

    from app.local_config import WorkerConfigService

    service = WorkerConfigService()
    local = service.load()
    return WorkerSettings(
        server_url=local.server_url,
        device_id=local.device_id,
        device_token=local.device_token,
        device_display_name=local.device_display_name,
        runtime_root=service.data_root / "runtime",
        log_directory=service.data_root / "logs",
        runtime_status_path=service.data_root / "runtime-status.json",
        images_dir=local.images_dir,
    )
