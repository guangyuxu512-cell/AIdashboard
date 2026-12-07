from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4
from pathlib import Path
import sys
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql.dml import Insert
from sqlalchemy.orm import Session

from app.modules.access.contracts import ActorContext
from app.modules.access.enums import DataScope
from app.modules.access.models import Team, TeamDeviceAccess
from app.modules.devices.models import Device
from app.modules.devices.repository import DeviceRepository
from app.modules.workers.exceptions import WorkerAuthenticationError
from app.modules.workers.models import DeviceRuntime, WorkerDeviceCredential
from app.modules.workers.schemas import WorkerHeartbeat
from app.modules.workers.service import WorkerService
from app.modules.workers.watchdog_contract import WatchdogReport
from app.modules.workers.watchdog_models import DeviceWatchdogStatus
from app.modules.workers.watchdog_service import save_watchdog_report, watchdog_overview
from app.core.database import get_database_session
from app.modules.workers.api import router as worker_router

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "watchdog"))
from siyu_guard.reporting import report_once
from siyu_guard.storage import write_json


pytestmark = pytest.mark.integration


def test_watchdog_report_is_authenticated_team_scoped_and_does_not_touch_worker_heartbeat(postgresql_engine):
    team_a, team_b, device_a, device_b = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    try:
        with Session(postgresql_engine, expire_on_commit=False) as session:
            session.add_all([Team(team_id=team_a, name=f"watchdog-a-{team_a.hex}"),
                             Team(team_id=team_b, name=f"watchdog-b-{team_b.hex}")])
            session.flush()
            session.add_all([Device(device_id=device_a, team_id=team_a, display_name="设备 A"),
                             Device(device_id=device_b, team_id=team_b, display_name="设备 B")])
            session.flush()
            session.add_all([TeamDeviceAccess(team_id=team_a, device_id=device_a),
                             TeamDeviceAccess(team_id=team_b, device_id=device_b)])
            session.commit()
            worker = WorkerService(session)
            token = worker.issue_token(device_a)
            principal = worker.authenticate(device_a, token)
            with pytest.raises(WorkerAuthenticationError):
                worker.authenticate(device_b, token)
            worker.heartbeat(principal, WorkerHeartbeat(worker_version="0.5.26", started_at=now), now=now)
            report = WatchdogReport.model_validate({"version":"0.1.2", "items":[
                {"id":"rpa", "name":"店群", "kind":"rpa", "state":"running"}]})
            save_watchdog_report(session, principal.device_id, report)
            report.items[0].state = "network_error"
            save_watchdog_report(session, principal.device_id, report)
            actor = ActorContext(user_id=uuid4(), user_display_name="test", team_id=team_a,
                membership_id=uuid4(), role_code="member", data_scope=DataScope.TEAM)
            visible = DeviceRepository(session).list_all_for_actor(actor=actor)
            assert {device.device_id for device in visible} == {device_a}
            result = watchdog_overview(session, visible)
            assert len(result) == 1 and result[0].items[0].state == "network_error"
            assert session.get(DeviceRuntime, device_a).last_seen_at == now
            assert session.get(DeviceWatchdogStatus, device_b) is None
    finally:
        with Session(postgresql_engine) as session:
            session.execute(delete(DeviceWatchdogStatus).where(DeviceWatchdogStatus.device_id.in_([device_a, device_b])))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id.in_([device_a, device_b])))
            session.execute(delete(WorkerDeviceCredential).where(WorkerDeviceCredential.device_id.in_([device_a, device_b])))
            session.execute(delete(TeamDeviceAccess).where(TeamDeviceAccess.device_id.in_([device_a, device_b])))
            session.execute(delete(Device).where(Device.device_id.in_([device_a, device_b])))
            session.execute(delete(Team).where(Team.team_id.in_([team_a, team_b])))
            session.commit()


def test_actual_reporter_to_device_api_and_database(postgresql_engine, tmp_path):
    team_id, device_id = uuid4(), uuid4()
    try:
        with Session(postgresql_engine) as session:
            session.add(Team(team_id=team_id, name=f"reporter-{team_id.hex}"))
            session.flush()
            session.add(Device(device_id=device_id, team_id=team_id, display_name="验收设备"))
            session.commit()
            token = WorkerService(session).issue_token(device_id)
        app = FastAPI()
        app.include_router(worker_router)
        def database():
            with Session(postgresql_engine) as session:
                yield session
        app.dependency_overrides[get_database_session] = database
        api = TestClient(app)
        def send(request):
            response = api.request(request.method, str(request.url.path), headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content, headers=dict(response.headers))
        def client_factory(**options):
            return httpx.Client(transport=httpx.MockTransport(send), **options)
        root, runtime = tmp_path / "guard", tmp_path / "runtime"
        write_json(runtime / "config.json", {"server_url":"https://center.example", "device_id":str(device_id),
                   "device_token_protected":"synthetic-encrypted"})
        write_json(root / "status.json", {"updated_at":time.time(), "items":[
            {"id":"rpa", "name":"店群", "kind":"rpa", "state":"运行中", "private_path":"must-not-be-sent"}]})
        assert report_once(root, runtime, lambda _: token, client_factory=client_factory)
        with Session(postgresql_engine) as session:
            row = session.get(DeviceWatchdogStatus, device_id)
            assert row is not None
            assert row.items == [{"id":"rpa", "name":"店群", "kind":"rpa", "state":"running"}]
            assert session.get(DeviceRuntime, device_id) is None
        observed = datetime.now(UTC).isoformat()
        write_json(root / "status.json", {"updated_at":time.time(), "items":[
            {"id":"listing", "name":"上架", "kind":"listing", "state":"工作中"},
            {"id":"window-a", "name":"窗口 A", "kind":"listing_window", "state":"valid", "observed_at":observed},
            {"id":"window-b", "name":"窗口 B", "kind":"listing_window", "state":"needs_verification", "observed_at":observed}]})
        assert report_once(root, runtime, lambda _: token, client_factory=client_factory)
        with Session(postgresql_engine) as session:
            row = session.get(DeviceWatchdogStatus, device_id)
            assert [item['state'] for item in row.items] == ['busy']
            assert row.items[0]['kind'] == 'task_app'
            assert [item['state'] for item in row.listing_windows] == ['valid', 'needs_verification']
            device = session.get(Device, device_id)
            projected = watchdog_overview(session, [device])[0]
            assert [item.state for item in projected.items] == ['busy', 'valid', 'needs_verification']
            assert projected.items[1].observed_at is not None
            write_json(root / "status.json", {"updated_at":time.time(), "items":[
                {"id":"listing", "name":"上架", "kind":"listing", "state":"工作中 · 结果待核查"},
                {"id":"window-a", "name":"窗口 A", "kind":"listing_window", "state":"valid", "observed_at":observed},
                {"id":"window-b", "name":"窗口 B", "kind":"listing_window", "state":"needs_verification", "observed_at":observed}]})
            assert report_once(root, runtime, lambda _: token, client_factory=client_factory)
            session.expire_all()
            row = session.get(DeviceWatchdogStatus, device_id)
            assert row.items[0]['kind'] == 'task_app'
            assert row.items[0]['state'] == 'uncertain' and row.items[0]['process_state'] == 'busy'
            projected = watchdog_overview(session, [session.get(Device, device_id)])[0]
            assert projected.items[0].process_state == 'busy' and projected.items[0].state == 'uncertain'
            assert [item.state for item in projected.items[1:]] == ['valid', 'needs_verification']
            # A rolled-back old server writes only its original fields. Its
            # heartbeat must not make the new window observations look fresh.
            legacy_seen = row.last_seen_at + timedelta(seconds=1)
            session.execute(update(DeviceWatchdogStatus).where(DeviceWatchdogStatus.device_id == device_id).values(
                version='0.1.3', items=[{'id': 'bit', 'name': '比特', 'kind': 'bit', 'state': 'running'}],
                last_seen_at=legacy_seen))
            session.commit()
            session.expire_all()
            projected = watchdog_overview(session, [session.get(Device, device_id)], now=legacy_seen)[0]
            assert [item.state for item in projected.items] == ['running', 'unknown', 'unknown']
    finally:
        with Session(postgresql_engine) as session:
            session.execute(delete(DeviceWatchdogStatus).where(DeviceWatchdogStatus.device_id == device_id))
            session.execute(delete(WorkerDeviceCredential).where(WorkerDeviceCredential.device_id == device_id))
            session.execute(delete(Device).where(Device.device_id == device_id))
            session.execute(delete(Team).where(Team.team_id == team_id))
            session.commit()


def test_sequence_fences_delayed_snapshots_per_device_and_preserves_legacy_rollback(postgresql_engine):
    team_id, device_a, device_b = uuid4(), uuid4(), uuid4()
    def report(sequence, state='valid'):
        return WatchdogReport.model_validate({'version': '0.1.4', 'sequence': sequence, 'items': [
            {'id': 'window', 'name': '窗口', 'kind': 'listing_window', 'state': state,
             'observed_at': datetime.now(UTC).isoformat()}]})
    try:
        with Session(postgresql_engine) as session:
            session.add(Team(team_id=team_id, name=f'watchdog-order-{team_id.hex}'))
            session.flush()
            session.add_all([Device(device_id=device_a, team_id=team_id, display_name='A'),
                             Device(device_id=device_b, team_id=team_id, display_name='B')])
            session.commit()
            assert save_watchdog_report(session, device_a, report(10))
            assert save_watchdog_report(session, device_b, report(10))

        entered, release = Event(), Event()
        class DelayedSession(Session):
            def execute(self, statement, *args, **kwargs):
                if isinstance(statement, Insert):
                    entered.set()
                    assert release.wait(15)
                return super().execute(statement, *args, **kwargs)

        def delayed_old_report():
            with DelayedSession(postgresql_engine) as session:
                return save_watchdog_report(session, device_a, report(11, 'valid'))

        with ThreadPoolExecutor(max_workers=1) as executor:
            old = executor.submit(delayed_old_report)
            assert entered.wait(15)
            with Session(postgresql_engine) as session:
                assert save_watchdog_report(session, device_a, report(12, 'expired'))
            release.set()
            assert old.result(timeout=15) is False
        with Session(postgresql_engine) as session:
            a = session.get(DeviceWatchdogStatus, device_a)
            b = session.get(DeviceWatchdogStatus, device_b)
            assert a.report_sequence == 12 and a.listing_windows[0]['state'] == 'expired'
            assert b.report_sequence == 10 and b.listing_windows[0]['state'] == 'valid'
            legacy = WatchdogReport.model_validate({'version': '0.1.3', 'items': []})
            assert save_watchdog_report(session, device_a, legacy) is False
            a = session.get(DeviceWatchdogStatus, device_a)
            a.last_seen_at = datetime.now(UTC) - timedelta(minutes=6)
            session.commit()
            assert save_watchdog_report(session, device_a, legacy)
            session.expire_all()
            assert session.get(DeviceWatchdogStatus, device_a).report_sequence == 12
            assert not save_watchdog_report(session, device_a, report(11))
            assert save_watchdog_report(session, device_a, report(13, 'valid'))
    finally:
        with Session(postgresql_engine) as session:
            session.execute(delete(DeviceWatchdogStatus).where(DeviceWatchdogStatus.device_id.in_([device_a, device_b])))
            session.execute(delete(Device).where(Device.device_id.in_([device_a, device_b])))
            session.execute(delete(Team).where(Team.team_id == team_id))
            session.commit()


def test_postgresql_accepts_bounded_large_window_snapshots(postgresql_engine):
    team_id, device_id = uuid4(), uuid4()
    try:
        with Session(postgresql_engine) as session:
            session.add(Team(team_id=team_id, name=f'watchdog-capacity-{team_id.hex}'))
            session.flush()
            session.add(Device(device_id=device_id, team_id=team_id, display_name='容量测试'))
            session.commit()
            windows = [{'id': f'w-{i}', 'name': f'窗口 {i}', 'kind': 'listing_window', 'state': 'unknown'}
                       for i in range(1000)]
            assert save_watchdog_report(session, device_id, WatchdogReport.model_validate(
                {'version': '0.1.4', 'sequence': 100, 'items': windows}))
            assert len(session.get(DeviceWatchdogStatus, device_id).listing_windows) == 1000
            with pytest.raises(ValueError):
                WatchdogReport.model_validate({'version': '0.1.4', 'sequence': 101, 'items': windows + windows[:1]})
    finally:
        with Session(postgresql_engine) as session:
            session.execute(delete(DeviceWatchdogStatus).where(DeviceWatchdogStatus.device_id == device_id))
            session.execute(delete(Device).where(Device.device_id == device_id))
            session.execute(delete(Team).where(Team.team_id == team_id))
            session.commit()
