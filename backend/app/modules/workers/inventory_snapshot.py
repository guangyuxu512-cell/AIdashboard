"""Merge non-sensitive, revision-bound shop observations from a local executor."""
from datetime import datetime, timedelta
from uuid import UUID

from app.modules.workers.precheck_contract import RpaInventoryReport
from app.modules.workers.session_health import worker_session_observation


def merge_shop_snapshot(
    data: RpaInventoryReport,
    previous_installation_id: UUID | None,
    previous_shops: list[dict],
    *,
    now: datetime,
    workstation_invalid_precedence: bool = False,
) -> list[dict]:
    """Keep observations only for the same installation, shop and revision."""
    previous = {}
    if previous_installation_id == data.installation_id:
        previous = {
            (shop.get("localShopId"), shop.get("platformShopId"), shop.get("sessionRevision")): shop
            for shop in previous_shops
        }
    shops = []
    for shop in data.shops:
        row = shop.model_dump(mode="json", by_alias=True)
        old = previous.get((shop.local_shop_id, shop.platform_shop_id, shop.session_revision))
        if (old and shop.session_revision and row["compassSessionVerified"] is None
                and type(old.get("compassSessionVerified")) is bool):
            row["compassSessionVerified"] = old["compassSessionVerified"]
        for compass, status_field, time_field, checked_at in (
            (False, "sessionStatus", "sessionCheckedAt", shop.session_checked_at),
            (True, "compassSessionStatus", "compassSessionCheckedAt", shop.compass_session_checked_at),
        ):
            if checked_at and checked_at > now + timedelta(minutes=5):
                checked_at = None
                row[status_field], row[time_field] = None, None
            old_observation = (
                worker_session_observation(old, now=now, compass=compass, include_expired_valid=True)
                if old else None
            )
            retain_old = bool(old_observation and (checked_at is None or old_observation[1] > checked_at))
            if workstation_invalid_precedence and old_observation and row[status_field] in ("valid", "invalid"):
                if old_observation[0] == "invalid" and row[status_field] == "valid":
                    retain_old = True
                elif old_observation[0] == "valid" and row[status_field] == "invalid":
                    retain_old = False
            if old_observation and retain_old:
                row[status_field], row[time_field] = old_observation[0], old_observation[1].isoformat()
        shops.append(row)
    return shops
