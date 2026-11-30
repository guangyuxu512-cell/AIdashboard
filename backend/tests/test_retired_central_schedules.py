import asyncio

from fastapi.testclient import TestClient

from app.core.config import Settings
import app.main as main


def test_retirement_removes_schedule_routes_and_never_starts_scanner(monkeypatch):
    settings = Settings(_env_file=None, central_schedules_retired=True,
                        worker_schedule_execution_enabled=True, operations_schedule_execution_enabled=True)
    monkeypatch.setattr(main, 'get_settings', lambda: settings)
    started = []

    async def scheduled():
        started.append(True)
        await asyncio.Event().wait()

    async def parked():
        await asyncio.Event().wait()

    monkeypatch.setattr(main, 'trigger_due_schedules_forever', scheduled)
    monkeypatch.setattr(main, 'reconcile_lost_tasks_forever', parked)
    monkeypatch.setattr(main, 'reconcile_offline_devices_forever', parked)
    monkeypatch.setattr(main, 'purge_expired_task_events_forever', parked)
    app = main.create_app()
    with TestClient(app) as client:
        assert client.get('/api/v1/schedules').status_code == 404
        assert client.get('/api/v1/operations-selection-schedules/11111111-1111-1111-1111-111111111111').status_code == 404
        paths = app.openapi()['paths']
        assert '/api/v1/worker/heartbeat' in paths
        assert '/api/v1/worker/rpa-shop-inventory' in paths
        assert '/internal/applications/v1/worker-prechecks' in paths
        assert '/api/v1/schedules' not in paths
    assert started == []
