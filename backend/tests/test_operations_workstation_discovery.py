from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.devices.api import (get_device_authorized_actor, get_device_service,
                                     get_worker_service, router)
from app.modules.devices.exceptions import DeviceNotFoundError
from app.modules.devices.schemas import DeviceLocalShopInventoryRead
from app.modules.devices.service import DeviceService
from app.modules.workstations.schemas import WorkstationIdentity
from app.modules.workstations.service import WorkstationService, WorkstationStaleReport


def fixture(age=0, *, released=False, enabled=True, inventory_age=0):
    now, device_id = datetime.now(UTC), uuid4()
    device = SimpleNamespace(device_id=device_id, enabled=enabled)
    record = SimpleNamespace(device_id=device_id, last_seen_at=now - timedelta(seconds=age),
        released_at=now if released else None, app_version='0.6.0-dev.110', instance_id=uuid4(), generation=3,
        last_inventory_at=now - timedelta(seconds=inventory_age), inventory_available=True,
        shops=[{'localShopId': 'local-a', 'platformShopId': '123', 'shopName': '测试店',
                'platform': 'douyin', 'sessionStored': True, 'sessionRevision': 'a' * 64,
                'compassSessionVerified': True}],
        capabilities=[{'skill_id': 'douyin.compass_selection', 'version': '1.1.0'},
                      {'skill_id': 'douyin.category_schema', 'version': '2.0.3'}])
    repository, session = Mock(), Mock()
    repository.get_for_actor.return_value = device
    session.get.return_value = record
    session.execute.return_value.all.return_value = []
    return device, record, DeviceService(session, repository=repository), session


def test_native_inventory_and_capability_are_reported_without_forging_worker_version():
    device, record, service, _ = fixture()
    inventory = service.get_workstation_local_shops(Mock(), device.device_id)
    assert inventory.available and inventory.shops[0].compass_session_verified is True
    assert 'sessionRevision' not in inventory.model_dump_json()
    capabilities = service.get_workstation_capabilities(Mock(), device.device_id)
    assert [(x['skill_id'], x['version'], x['runtime']) for x in capabilities] == [
        ('douyin.compass_selection', '1.1.0', 'rpa')]
    assert all('worker_version' not in item for item in capabilities)
    with patch('app.modules.devices.service.WorkstationRepository') as repo:
        repo.return_value.get_many.return_value = [record]
        runtimes = service.workstation_runtime_reads([device])
    assert runtimes[device.device_id].app_version == '0.6.0-dev.110'
    assert runtimes[device.device_id].connection_status == 'online'
    assert 'worker_version' not in runtimes[device.device_id].model_dump()


def test_marketing_is_exposed_only_when_the_workstation_reports_it():
    device, record, service, _ = fixture()
    assert all(item['skill_id'] != 'douyin.marketing'
               for item in service.get_workstation_capabilities(Mock(), device.device_id))
    record.capabilities.extend([{'skill_id': 'douyin.marketing', 'version': '1.0.0'},
                                {'skill_id': 'douyin.unknown', 'version': '1.0.0'}])
    capabilities = service.get_workstation_capabilities(Mock(), device.device_id)
    assert [(item['skill_id'], item['version'], item['runtime']) for item in capabilities] == [
        ('douyin.compass_selection', '1.1.0', 'rpa'), ('douyin.marketing', '1.0.0', 'rpa')]


@pytest.mark.parametrize('options', [dict(age=91), dict(released=True), dict(enabled=False), dict(inventory_age=301)])
def test_native_stale_state_cannot_be_allocated(options):
    device, _, service, _ = fixture(**options)
    inventory = service.get_workstation_local_shops(Mock(), device.device_id)
    assert not inventory.available
    assert inventory.shops[0].session_status == 'unknown'
    assert inventory.shops[0].compass_session_verified is None
    if options != {'inventory_age': 301}:
        assert service.get_workstation_capabilities(Mock(), device.device_id) == []


def test_native_inventory_does_not_bypass_device_scope():
    device, _, service, session = fixture()
    service.repository.get_for_actor.return_value = None
    with pytest.raises(DeviceNotFoundError):
        service.get_workstation_local_shops(Mock(), device.device_id)
    with pytest.raises(DeviceNotFoundError):
        service.get_workstation_capabilities(Mock(), device.device_id)
    session.get.assert_not_called()


def test_native_claim_identity_requires_current_live_instance_and_generation():
    device, record, _, _ = fixture()
    service = WorkstationService(Mock())
    service.repository = Mock()
    service.repository.get_many.return_value = [record]
    identity = WorkstationIdentity(instance_id=record.instance_id, generation=record.generation)
    service.require_live_instance(device.device_id, identity)
    for instance, generation in [(uuid4(), record.generation), (record.instance_id, record.generation + 1)]:
        with pytest.raises(WorkstationStaleReport):
            service.require_live_instance(device.device_id, WorkstationIdentity(instance_id=instance, generation=generation))
    record.last_seen_at = datetime.now(UTC) - timedelta(seconds=91)
    with pytest.raises(WorkstationStaleReport):
        service.require_live_instance(device.device_id, identity)
    record.last_seen_at = datetime.now(UTC) + timedelta(seconds=10)
    with pytest.raises(WorkstationStaleReport):
        service.require_live_instance(device.device_id, identity)
    record.last_seen_at, record.released_at = datetime.now(UTC), datetime.now(UTC)
    with pytest.raises(WorkstationStaleReport):
        service.require_live_instance(device.device_id, identity)


def test_existing_routes_default_to_worker_and_explicit_workstation_is_separate():
    app, service, worker, actor, device_id = FastAPI(), Mock(), Mock(), Mock(), uuid4()
    service.get_local_shops.return_value = DeviceLocalShopInventoryRead(
        device_id=device_id, available=False, last_discovered_at=None, shops=[])
    service.get_workstation_local_shops.return_value = service.get_local_shops.return_value
    service.get_workstation_capabilities.return_value = []
    worker.get_skill_capability_reads.return_value = []
    app.include_router(router)
    app.dependency_overrides[get_device_authorized_actor] = lambda: actor
    app.dependency_overrides[get_device_service] = lambda: service
    app.dependency_overrides[get_worker_service] = lambda: worker
    with TestClient(app) as client:
        assert client.get(f'/api/v1/devices/{device_id}/local-shops').status_code == 200
        native_inventory = client.get(f'/api/v1/devices/{device_id}/local-shops?executor_kind=workstation')
        assert native_inventory.status_code == 200 and native_inventory.headers['cache-control'] == 'no-store'
        assert client.get(f'/api/v1/devices/{device_id}/skill-capabilities').status_code == 200
        native_capabilities = client.get(f'/api/v1/devices/{device_id}/skill-capabilities?executor_kind=workstation')
        assert native_capabilities.status_code == 200 and native_capabilities.headers['cache-control'] == 'no-store'
        assert client.get(f'/api/v1/devices/{device_id}/local-shops?executor_kind=invalid').status_code == 422
    service.get_local_shops.assert_called_once_with(actor, device_id)
    service.get_workstation_local_shops.assert_called_once_with(actor, device_id)
    service.get_workstation_capabilities.assert_called_once_with(actor, device_id)
    worker.get_skill_capability_reads.assert_called_once_with(device_id)
