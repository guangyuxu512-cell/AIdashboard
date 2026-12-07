from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.database import get_database_session
from app.modules.devices.api import router as device_router, get_device_authorized_actor, get_device_service
from app.modules.workers.api import router as worker_router
from app.modules.workers.auth import get_worker_principal
from app.modules.workers.service import WorkerPrincipal
from app.modules.workers.watchdog_contract import WatchdogReport
from app.modules.workers.watchdog_service import save_watchdog_report, watchdog_overview


def test_report_contract_rejects_credentials_unknown_fields_and_duplicate_items():
    item = {"id": "a", "name": "浏览器", "kind": "bit", "state": "network_error"}
    assert WatchdogReport.model_validate({"version": "0.1.2", "items": [item]}).items[0].state == "network_error"
    for payload in (
        {"version": "0.1.2", "items": [{**item, "cookie": "synthetic"}]},
        {"version": "0.1.2", "items": [item, item]},
        {"version": "0.1.2", "items": [{**item, "state": "arbitrary"}]},
        {"version": "0.1.2", "sequence": True, "items": [item]},
        {"version": "0.1.2", "sequence": 0, "items": [item]},
    ):
        with pytest.raises(ValidationError):
            WatchdogReport.model_validate(payload)
    with pytest.raises(ValidationError):
        WatchdogReport.model_validate({'version': '0.1.4', 'items': [
            {**item, 'id': f'program-{i}'} for i in range(101)]})


def test_listing_pending_process_detail_is_additive_and_limited_to_uncertain_software():
    base = {'id': 'listing', 'name': '上架', 'kind': 'listing', 'state': 'uncertain'}
    for process in ('running', 'busy', 'offline', 'diagnostic', 'starting', 'error'):
        report = WatchdogReport.model_validate({'version': '0.1.6', 'items': [{**base, 'process_state': process}]})
        persisted = report.items[0].model_copy(update={'kind': 'task_app'}).model_dump(mode='json', exclude_none=True)
        assert WatchdogReport.model_validate({'version': '0.1.6', 'items': [persisted]}).items[0].process_state == process
    assert WatchdogReport.model_validate({'version': '0.1.5', 'items': [base]}).items[0].process_state is None
    for item in ({**base, 'kind': 'bit', 'process_state': 'running'},
                 {**base, 'state': 'busy', 'process_state': 'running'},
                 {**base, 'process_state': 'arbitrary'},
                 {**base, 'process_state': 'running', 'token': 'synthetic'}):
        with pytest.raises(ValidationError):
            WatchdogReport.model_validate({'version': '0.1.6', 'items': [item]})


def test_report_endpoint_requires_device_credential_and_uses_device_identity(monkeypatch):
    device_id = uuid4()
    saved = []
    app = FastAPI()
    app.include_router(worker_router)
    app.dependency_overrides[get_database_session] = lambda: object()
    def auth(authorization: str | None = Header(default=None)):
        if authorization != "Bearer synthetic-device":
            raise HTTPException(status_code=401)
        return WorkerPrincipal(device_id=device_id)
    app.dependency_overrides[get_worker_principal] = auth
    monkeypatch.setattr("app.modules.workers.api.save_watchdog_report", lambda _, identity, data: saved.append((identity, data)))
    api = TestClient(app)
    payload = {"version": "0.1.2", "items": [{"id": "a", "name": "店群", "kind": "rpa", "state": "running"}]}
    assert api.put("/api/v1/worker/watchdog-status", json=payload).status_code == 401
    assert api.put("/api/v1/worker/watchdog-status", json={**payload, "device_id": str(uuid4())},
                   headers={"Authorization": "Bearer synthetic-device"}).status_code == 422
    assert api.put("/api/v1/worker/watchdog-status", json=payload,
                   headers={"Authorization": "Bearer synthetic-device"}).status_code == 204
    assert saved[0][0] == device_id
    dual = {'version': '0.1.6', 'sequence': 1, 'items': [
        {'id': 'listing', 'name': '上架', 'kind': 'listing', 'state': 'uncertain', 'process_state': 'busy'},
    ]}
    assert api.put("/api/v1/worker/watchdog-status", json=dual,
                   headers={"Authorization": "Bearer synthetic-device"}).status_code == 204
    assert saved[-1][0] == device_id and saved[-1][1].items[0].process_state == 'busy'
    monkeypatch.setattr("app.modules.workers.api.save_watchdog_report", lambda *_: False)
    assert api.put("/api/v1/worker/watchdog-status", json={**payload, "sequence": 1},
                   headers={"Authorization": "Bearer synthetic-device"}).status_code == 409


def test_report_freshness_is_independent_of_worker_and_stale_details_are_dated():
    now, device_id = datetime.now(UTC), uuid4()
    device = SimpleNamespace(device_id=device_id, display_name="测试设备", enabled=True)
    row = SimpleNamespace(device_id=device_id, version="0.1.2", items=[], last_seen_at=now - timedelta(seconds=91))
    session = SimpleNamespace(scalars=lambda _: [row])
    result = watchdog_overview(session, [device], now=now)
    assert result[0].connection_status == "offline"
    assert result[0].last_seen_at == row.last_seen_at
    row.last_seen_at = now - timedelta(seconds=20)
    assert watchdog_overview(session, [device], now=now)[0].connection_status == "online"
    assert watchdog_overview(SimpleNamespace(scalars=lambda _: []), [device], now=now)[0].connection_status == "not_configured"


def test_overview_requires_device_access():
    app = FastAPI()
    app.include_router(device_router)
    def denied():
        raise HTTPException(status_code=403)
    app.dependency_overrides[get_device_authorized_actor] = denied
    app.dependency_overrides[get_database_session] = lambda: object()
    app.dependency_overrides[get_device_service] = lambda: object()
    assert TestClient(app).get("/api/v1/devices/watchdog-overview").status_code == 403


def test_listing_window_contract_and_per_window_freshness():
    now, device_id = datetime.now(UTC), uuid4()
    fresh = {'id': 'window-a', 'name': '窗口 A', 'kind': 'listing_window', 'state': 'valid',
             'observed_at': now.isoformat()}
    stale = {**fresh, 'id': 'window-b', 'name': '窗口 B', 'state': 'expired',
             'observed_at': (now - timedelta(seconds=301)).isoformat()}
    pending = {**fresh, 'id': 'window-c', 'name': '窗口 C', 'state': 'unknown', 'observed_at': None}
    report = WatchdogReport.model_validate({'version': '0.1.4', 'items': [fresh, stale, pending]})
    assert [item.state for item in report.items] == ['valid', 'expired', 'unknown']
    for bad in ({**fresh, 'observed_at': None}, {**fresh, 'kind': 'listing'},
                {**fresh, 'state': 'busy'}, {**fresh, 'cookie': 'synthetic'}):
        with pytest.raises(ValidationError):
            WatchdogReport.model_validate({'version': '0.1.4', 'items': [bad]})
    device = SimpleNamespace(device_id=device_id, display_name='测试设备', enabled=True)
    row = SimpleNamespace(device_id=device_id, version='0.1.4', items=[], listing_windows=[fresh, stale, pending],
                          listing_windows_received_at=now, last_seen_at=now)
    session = SimpleNamespace(scalars=lambda _: [row])
    assert [item.state for item in watchdog_overview(session, [device], now=now)[0].items] == ['valid', 'unknown', 'unknown']
    row.listing_windows_received_at = now - timedelta(seconds=1)
    assert all(item.state == 'unknown' for item in watchdog_overview(session, [device], now=now)[0].items)
    row.listing_windows_received_at = now
    row.last_seen_at = now - timedelta(seconds=91)
    assert all(item.state == 'unknown' for item in watchdog_overview(session, [device], now=now)[0].items)


def test_future_device_clock_cannot_permanently_fence_a_device():
    device_id = uuid4()
    session = SimpleNamespace(get=lambda *_: SimpleNamespace(enabled=True, deleted_at=None))
    future_sequence = int((datetime.now(UTC).timestamp() + 3600) * 1_000_000_000)
    report = WatchdogReport.model_validate({'version': '0.1.4', 'sequence': future_sequence, 'items': []})
    assert save_watchdog_report(session, device_id, report) is False
