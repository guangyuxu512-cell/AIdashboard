from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.workers.inventory_snapshot import merge_shop_snapshot
from app.modules.workers.precheck_contract import RpaInventoryReport
from app.modules.workstations.schemas import WorkstationReport
from app.modules.workstations.service import WorkstationService


@pytest.mark.parametrize("status_field,time_field", [
    ("sessionStatus", "sessionCheckedAt"),
    ("compassSessionStatus", "compassSessionCheckedAt"),
])
@pytest.mark.parametrize("old_status,old_offset,new_status,new_offset,expected_status,expected_offset", [
    ("valid", 10, "invalid", 20, "invalid", 20),
    ("invalid", 20, "valid", 10, "invalid", 20),
    ("invalid", 10, "invalid", 20, "invalid", 10),
    ("invalid", 20, "invalid", 10, "invalid", 10),
    ("valid", 10, "valid", 20, "valid", 10),
    ("valid", 20, "valid", 10, "valid", 10),
])
def test_workstation_preserves_confirmed_invalid_per_domain_and_original_time(
    status_field, time_field, old_status, old_offset, new_status, new_offset, expected_status, expected_offset,
):
    now, installation = datetime.now(UTC), uuid4()
    base = {"localShopId": "local-1", "platformShopId": "123", "shopName": "测试", "platform": "douyin",
            "sessionStored": True, "sessionRevision": "a" * 64}
    old = {**base, status_field: old_status, time_field: (now - timedelta(seconds=old_offset)).isoformat()}
    new = {**base, status_field: new_status, time_field: (now - timedelta(seconds=new_offset)).isoformat()}
    data = RpaInventoryReport.model_validate({"available": True, "installation_id": installation, "shops": [new]})
    row = merge_shop_snapshot(data, installation, [old], now=now, workstation_invalid_precedence=True)[0]
    assert row[status_field] == expected_status
    assert datetime.fromisoformat(row[time_field].replace("Z", "+00:00")) == now - timedelta(seconds=expected_offset)
    other = "compassSessionStatus" if status_field == "sessionStatus" else "sessionStatus"
    assert row[other] is None


@pytest.mark.parametrize("changed", ["installation", "revision", "local", "platform"])
def test_workstation_failure_does_not_cross_installation_shop_or_revision(changed):
    now, installation = datetime.now(UTC), uuid4()
    base = {"localShopId": "local-1", "platformShopId": "123", "shopName": "测试", "platform": "douyin",
            "sessionStored": True, "sessionRevision": "a" * 64}
    old = {**base, "sessionStatus": "invalid", "sessionCheckedAt": now.isoformat()}
    new = {**base, "sessionStatus": "valid", "sessionCheckedAt": now.isoformat()}
    new_installation = uuid4() if changed == "installation" else installation
    if changed == "revision":
        new["sessionRevision"] = "b" * 64
    elif changed == "local":
        new["localShopId"] = "local-2"
    elif changed == "platform":
        new["platformShopId"] = "456"
    data = RpaInventoryReport.model_validate({"available": True, "installation_id": new_installation, "shops": [new]})
    assert merge_shop_snapshot(data, installation, [old], now=now, workstation_invalid_precedence=True)[0]["sessionStatus"] == "valid"


def test_old_worker_keeps_its_existing_time_based_merge():
    now, installation = datetime.now(UTC), uuid4()
    base = {"localShopId": "local-1", "platformShopId": "123", "shopName": "测试", "platform": "douyin",
            "sessionStored": True, "sessionRevision": "a" * 64}
    old = {**base, "sessionStatus": "invalid", "sessionCheckedAt": (now - timedelta(seconds=20)).isoformat()}
    new = {**base, "sessionStatus": "valid", "sessionCheckedAt": (now - timedelta(seconds=10)).isoformat()}
    data = RpaInventoryReport.model_validate({"available": True, "installation_id": installation, "shops": [new]})
    assert merge_shop_snapshot(data, installation, [old], now=now)[0]["sessionStatus"] == "valid"


def test_future_or_unknown_workstation_observation_does_not_invent_a_failure():
    now, installation = datetime.now(UTC), uuid4()
    base = {"localShopId": "local-1", "platformShopId": "123", "shopName": "测试", "platform": "douyin",
            "sessionStored": True, "sessionRevision": "a" * 64}
    for new in (base, {**base, "sessionStatus": "invalid", "sessionCheckedAt": (now + timedelta(hours=1)).isoformat()}):
        data = RpaInventoryReport.model_validate({"available": True, "installation_id": installation, "shops": [new]})
        row = merge_shop_snapshot(data, installation, [], now=now, workstation_invalid_precedence=True)[0]
        assert row["sessionStatus"] is None
        assert row["sessionCheckedAt"] is None


def test_workstation_report_corrects_old_misreported_valid_and_recovers_on_new_revision():
    now, installation, instance, device = datetime.now(UTC), uuid4(), uuid4(), uuid4()
    base = {"localShopId": "local-1", "platformShopId": "123", "shopName": "测试", "platform": "douyin",
            "sessionStored": True, "sessionRevision": "a" * 64}
    record = SimpleNamespace(instance_id=instance, generation=1, released_at=None, last_sequence=0,
        report_digest=None, last_seen_at=None, installation_id=installation,
        shops=[{**base, "sessionStatus": "valid", "sessionCheckedAt": now.isoformat()}])
    session = Mock()
    service = WorkstationService(session)
    service._lock_enabled_device = Mock()
    service.repository = Mock()
    service.repository.get_for_update.return_value = record

    def report(sequence, shop):
        value = WorkstationReport.model_validate({"instance_id": instance, "generation": 1, "sequence": sequence,
            "capabilities": [], "inventory": {"available": True, "installation_id": installation, "shops": [shop]}})
        service.report(device, value, now=now + timedelta(seconds=sequence))

    failure_at = now - timedelta(minutes=1)
    report(1, {**base, "sessionStatus": "invalid", "sessionCheckedAt": failure_at.isoformat()})
    assert record.shops[0]["sessionStatus"] == "invalid"
    assert datetime.fromisoformat(record.shops[0]["sessionCheckedAt"].replace("Z", "+00:00")) == failure_at
    report(2, {**base, "sessionStatus": "valid", "sessionCheckedAt": (now + timedelta(seconds=2)).isoformat()})
    assert record.shops[0]["sessionStatus"] == "invalid"
    report(3, {**base, "sessionRevision": "b" * 64, "sessionStatus": "valid",
               "sessionCheckedAt": (now + timedelta(seconds=3)).isoformat()})
    assert record.shops[0]["sessionStatus"] == "valid"
