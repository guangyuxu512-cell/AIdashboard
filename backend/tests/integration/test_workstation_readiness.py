"""Real PostgreSQL tests for native/legacy readiness and fencing."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4
import os
from pathlib import Path
import subprocess
import sys

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_database_session
from app.main import create_app
from app.modules.access.contracts import ActorContext
from app.modules.access.enums import DataScope
from app.modules.access.models import Team
from app.modules.devices.models import Device
from app.modules.devices.service import DeviceService
from app.modules.sessions.application_auth import ApplicationPrincipal, ClientGrant, DeviceShopGrant
from app.modules.tasks.models import Task
from app.modules.users.models import User
from app.modules.workers.models import DeviceRuntime, DeviceSkillCapability, WorkerDeviceCredential
from app.modules.workers.precheck_api import _precheck_authenticator
from app.modules.workers.precheck_models import WorkerRpaShopInventory
from app.modules.workers.precheck_service import WorkerPrecheckService
from app.modules.workers.security import hash_worker_token
from app.modules.workstations.api import _workstation_authenticator
from app.modules.workstations.models import WorkstationReadiness
from app.modules.workstations.precheck import WorkstationPrecheckView
from app.modules.workstations.schemas import WorkstationIdentity, WorkstationRegistration, WorkstationReport
from app.modules.workstations.service import WorkstationInstanceActive, WorkstationService, WorkstationStaleReport


pytestmark = pytest.mark.integration
TOKEN = "ccw_" + "x" * 48  # Synthetic test credential only.


def fixture_token(device_id):
    # Distinct per fixture so a separate synthetic HTTP server can run at once.
    return "ccw_" + device_id.hex * 2


class Authorizer:
    def __init__(self, grant):
        self.grant = grant

    def authenticate(self, client_id, token):
        assert client_id == self.grant.client_id
        return ApplicationPrincipal(self.grant, token)


def inventory(installation, *, status=None, checked_at=None, revision="a" * 64, available=True):
    if not available:
        return {"available": False}
    shop = {"localShopId": "local-1", "platformShopId": "123", "shopName": "synthetic",
            "platform": "douyin", "sessionStored": True, "sessionRevision": revision}
    if status is not None:
        shop.update(sessionStatus=status, sessionCheckedAt=checked_at.isoformat())
    return {"available": True, "installation_id": str(installation), "shops": [shop]}


def report(instance, generation, sequence, inv=None, version="2.0.3"):
    return WorkstationReport.model_validate({"instance_id": instance, "generation": generation, "sequence": sequence,
        "capabilities": [{"skill_id": "douyin.category_schema", "version": version}], "inventory": inv})


@pytest.fixture
def devices(postgresql_engine):
    with postgresql_engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) in {
            "control_center_feat_rpa_native_readiness", "control_center_integration"
        }
    user_id, team_id, device_id, other_id, installation = (uuid4() for _ in range(5))
    now = datetime.now(UTC)
    with Session(postgresql_engine) as session:
        # A shared Integration database may already have its one super user;
        # use it read-only rather than violating the unique-superuser index.
        existing_super = session.scalar(select(User).where(User.is_super_account.is_(True)))
        owns_user = existing_super is None
        if owns_user:
            session.add(User(user_id=user_id, display_name="synthetic workstation", enabled=True, is_super_account=True))
        else:
            if not existing_super.enabled:
                pytest.fail("Integration super user is disabled; test will not change it")
            user_id = existing_super.user_id
        session.add(Team(team_id=team_id, name="synthetic workstation", enabled=True))
        session.flush()
        session.add_all([Device(device_id=device_id, team_id=team_id, display_name="synthetic device", enabled=True),
                         Device(device_id=other_id, team_id=team_id, display_name="other device", enabled=True)])
        session.flush()
        session.add_all([WorkerDeviceCredential(device_id=device_id, token_hash=hash_worker_token(fixture_token(device_id)), enabled=True),
            DeviceRuntime(device_id=device_id, worker_version="0.5.26", started_at=now, last_seen_at=now,
                          connection_status="online"),
            DeviceSkillCapability(device_id=device_id, skill_id="douyin.category_schema", display_name="test",
                                  runtime="python", skill_version="2.0.3", classification="business"),
            WorkerRpaShopInventory(device_id=device_id, installation_id=installation, available=True,
                                   last_discovered_at=now, shops=inventory(installation)["shops"])])
        session.commit()
    grant = ClientGrant(client_id="pdc-test", token_sha256="a" * 64, authorized_by_user_id=user_id,
        enabled=True, worker_precheck_enabled=True, device_ids=(device_id,),
        device_shops=(DeviceShopGrant(device_id=device_id, local_shop_id="local-1", platform_shop_id="123"),))
    principal = ApplicationPrincipal(grant, "synthetic-token")
    yield postgresql_engine, principal, Authorizer(grant), device_id, other_id, installation
    with Session(postgresql_engine) as session:
        session.execute(delete(WorkstationReadiness).where(WorkstationReadiness.device_id.in_([device_id, other_id])))
        session.execute(delete(Task).where(Task.target_device_id.in_([device_id, other_id])))
        session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id == device_id))
        session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id == device_id))
        session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id == device_id))
        session.execute(delete(WorkerDeviceCredential).where(WorkerDeviceCredential.device_id == device_id))
        session.execute(delete(Device).where(Device.device_id.in_([device_id, other_id])))
        session.execute(delete(Team).where(Team.team_id == team_id))
        if owns_user:
            session.execute(delete(User).where(User.user_id == user_id))
        session.commit()


def test_registration_lost_reply_and_old_instance_fencing(devices):
    engine, _, _, device_id, _, installation = devices
    first, second = uuid4(), uuid4()
    now = datetime.now(UTC)
    with Session(engine) as session:
        service = WorkstationService(session)
        request = WorkstationRegistration(instance_id=first, app_version="0.6.0-dev.109")
        assert service.register(device_id, request, now=now).generation == 1
        assert service.register(device_id, request, now=now + timedelta(seconds=20)).generation == 1
        initial = report(first, 1, 1, inventory(installation))
        assert not service.report(device_id, initial, now=now + timedelta(seconds=1)).duplicate
        duplicate = service.report(device_id, initial, now=now + timedelta(seconds=85))
        assert duplicate.duplicate and duplicate.last_seen_at == now + timedelta(seconds=1)
        with pytest.raises(WorkstationInstanceActive):
            service.register(device_id, WorkstationRegistration(instance_id=second, app_version="0.6.0"),
                             now=now + timedelta(seconds=90))
        session.rollback()
        assert service.register(device_id, WorkstationRegistration(instance_id=second, app_version="0.6.0"),
                                now=now + timedelta(seconds=92)).generation == 2
        with pytest.raises(WorkstationStaleReport):
            service.report(device_id, report(first, 1, 2), now=now + timedelta(seconds=93))
        session.rollback()
        with pytest.raises(WorkstationStaleReport):
            service.release(device_id, WorkstationIdentity(instance_id=first, generation=1))
        session.rollback()
        assert not service.report(device_id, report(second, 2, 1, inventory(installation)),
                                  now=now + timedelta(seconds=94)).duplicate
        service.release(device_id, WorkstationIdentity(instance_id=second, generation=2), now=now + timedelta(seconds=95))
        service.release(device_id, WorkstationIdentity(instance_id=second, generation=2), now=now + timedelta(seconds=96))
        with pytest.raises(WorkstationStaleReport):
            service.report(device_id, report(second, 2, 2), now=now + timedelta(seconds=97))


def test_concurrent_registration_and_duplicate_reports(devices):
    engine, _, _, device_id, _, installation = devices
    barrier = Barrier(12)
    now = datetime.now(UTC)
    instances = [uuid4() for _ in range(12)]
    def register(instance):
        with Session(engine) as session:
            barrier.wait(timeout=10)
            try:
                WorkstationService(session).register(device_id, WorkstationRegistration(instance_id=instance, app_version="1.0.0"), now=now)
                return instance
            except WorkstationInstanceActive:
                session.rollback()
                return None
    with ThreadPoolExecutor(max_workers=12) as pool:
        winners = [item for item in pool.map(register, instances) if item is not None]
    assert len(winners) == 1
    value = report(winners[0], 1, 1, inventory(installation))
    barrier = Barrier(12)
    def submit(_):
        with Session(engine) as session:
            barrier.wait(timeout=10)
            return WorkstationService(session).report(device_id, value, now=now).duplicate
    with ThreadPoolExecutor(max_workers=12) as pool:
        duplicates = list(pool.map(submit, range(12)))
    assert duplicates.count(False) == 1 and duplicates.count(True) == 11
    with Session(engine) as session:
        service = WorkstationService(session)
        with pytest.raises(WorkstationStaleReport):
            service.report(device_id, report(winners[0], 1, 1, inventory(installation), version="2.0.2"), now=now)
        session.rollback()
        assert not service.report(device_id, report(winners[0], 1, 3), now=now + timedelta(seconds=1)).duplicate
        with pytest.raises(WorkstationStaleReport):
            service.report(device_id, report(winners[0], 1, 2), now=now + timedelta(seconds=2))


def test_two_sources_authorization_freshness_and_no_worker_overwrite(devices):
    engine, principal, authorizer, device_id, _, installation = devices
    now, instance = datetime.now(UTC), uuid4()
    with Session(engine) as session:
        legacy = WorkerPrecheckService(session, authorizer)
        before = legacy.available_device_shops(principal)
        assert len(before) == 1 and before[0]["worker_version"] == "0.5.26"
        service = WorkstationService(session)
        service.register(device_id, WorkstationRegistration(instance_id=instance, app_version="0.6.0-dev.109"), now=now)
        service.report(device_id, report(instance, 1, 1, inventory(installation)), now=now)
        rows = WorkstationPrecheckView(session, legacy).list(principal, now=now)
        assert {row["executor_kind"] for row in rows} == {"worker", "workstation"}
        native = next(row for row in rows if row["executor_kind"] == "workstation")
        assert native["instance_id"] == instance and native["generation"] == 1
        assert native["executor_version"] == "0.6.0-dev.109" and native["session_status"] == "captured"
        assert "worker_version" not in native
        assert legacy.available_device_shops(principal) == before
        assert session.get(DeviceRuntime, device_id).worker_version == "0.5.26"
        service.report(device_id, report(instance, 1, 2), now=now + timedelta(seconds=80))
        later = WorkstationPrecheckView(session, legacy).list(principal, now=now + timedelta(seconds=301))
        assert all(row["executor_kind"] != "workstation" for row in later)
        service.report(device_id, report(instance, 1, 3, inventory(installation, available=False)), now=now + timedelta(seconds=302))
        stored = session.get(WorkstationReadiness, device_id)
        assert stored.shops and not stored.inventory_available


def test_snapshot_observations_do_not_flip_or_leak_across_revisions(devices):
    engine, principal, authorizer, device_id, _, installation = devices
    now, instance = datetime.now(UTC), uuid4()
    with Session(engine) as session:
        service = WorkstationService(session)
        view = WorkstationPrecheckView(session, WorkerPrecheckService(session, authorizer))
        service.register(device_id, WorkstationRegistration(instance_id=instance, app_version="0.6.0"), now=now)
        service.report(device_id, report(instance, 1, 1,
            inventory(installation, status="valid", checked_at=now)), now=now)
        service.report(device_id, report(instance, 1, 2, inventory(installation)), now=now + timedelta(seconds=1))
        native = [r for r in view.list(principal, now=now + timedelta(seconds=1)) if r["executor_kind"] == "workstation"]
        assert len(native) == 1 and native[0]["session_status"] == "valid"
        service.report(device_id, report(instance, 1, 3,
            inventory(installation, status="invalid", checked_at=now + timedelta(seconds=2))),
            now=now + timedelta(seconds=2))
        service.report(device_id, report(instance, 1, 4, inventory(installation)), now=now + timedelta(seconds=3))
        assert not [r for r in view.list(principal, now=now + timedelta(seconds=3)) if r["executor_kind"] == "workstation"]
        service.report(device_id, report(instance, 1, 5, inventory(installation, revision="b" * 64)),
                       now=now + timedelta(seconds=4))
        native = [r for r in view.list(principal, now=now + timedelta(seconds=4)) if r["executor_kind"] == "workstation"]
        assert len(native) == 1 and native[0]["session_status"] == "captured"
        assert session.get(WorkstationReadiness, device_id).shops[0]["sessionStatus"] is None
        service.report(device_id, report(instance, 1, 6,
            inventory(installation, status="valid", checked_at=now + timedelta(minutes=20), revision="c" * 64)),
            now=now + timedelta(seconds=5))
        assert session.get(WorkstationReadiness, device_id).shops[0]["sessionStatus"] is None
        native = [r for r in view.list(principal, now=now + timedelta(seconds=5)) if r["executor_kind"] == "workstation"]
        assert len(native) == 1 and native[0]["session_status"] == "captured"


def test_native_capability_and_authorized_shop_are_required(devices):
    engine, principal, authorizer, device_id, other_id, installation = devices
    now, instance, other_instance = datetime.now(UTC), uuid4(), uuid4()
    with Session(engine) as session:
        service = WorkstationService(session)
        view = WorkstationPrecheckView(session, WorkerPrecheckService(session, authorizer))
        service.register(device_id, WorkstationRegistration(instance_id=instance, app_version="0.6.0"), now=now)
        service.register(other_id, WorkstationRegistration(instance_id=other_instance, app_version="0.6.0"), now=now)
        service.report(other_id, report(other_instance, 1, 1, inventory(installation)), now=now)
        service.report(device_id, report(instance, 1, 1, inventory(installation), version="1.9.9"), now=now)
        assert not [r for r in view.list(principal, now=now) if r["executor_kind"] == "workstation"]
        items = inventory(installation)
        items["shops"][0]["localShopId"] = "ungranted-local"
        service.report(device_id, report(instance, 1, 2, items), now=now + timedelta(seconds=1))
        assert not [r for r in view.list(principal, now=now + timedelta(seconds=1)) if r["executor_kind"] == "workstation"]
        service.report(device_id, report(instance, 1, 3, inventory(installation)), now=now + timedelta(seconds=2))
        native = [r for r in view.list(principal, now=now + timedelta(seconds=2)) if r["executor_kind"] == "workstation"]
        assert len(native) == 1 and native[0]["device_id"] == device_id
        session.get(Device, device_id).enabled = False
        session.commit()
        assert not view.list(principal, now=now + timedelta(seconds=2))


def test_only_explicit_expiry_blocks_same_snapshot_not_network_error(devices):
    engine, principal, authorizer, device_id, _, installation = devices
    now, instance = datetime.now(UTC), uuid4()
    with Session(engine) as session:
        service = WorkstationService(session)
        view = WorkstationPrecheckView(session, WorkerPrecheckService(session, authorizer))
        service.register(device_id, WorkstationRegistration(instance_id=instance, app_version="0.6.0"), now=now)
        service.report(device_id, report(instance, 1, 1, inventory(installation)), now=now)
        device = session.get(Device, device_id)
        def failed(code):
            session.add(Task(team_id=device.team_id, created_by_user_id=principal.grant.authorized_by_user_id,
                target_device_id=device_id, skill_id="douyin.category_schema", execution_display_name="synthetic",
                status="failed", error_code=code, finished_at=now,
                input_json={"local_shop_id": "local-1", "platform_shop_id": "123", "_session_revision": "a" * 64}))
            session.commit()
        failed("PLATFORM_NETWORK_ERROR")
        assert len([r for r in view.list(principal, now=now) if r["executor_kind"] == "workstation"]) == 1
        failed("SHOP_SESSION_EXPIRED")
        assert not [r for r in view.list(principal, now=now) if r["executor_kind"] == "workstation"]
        service.report(device_id, report(instance, 1, 2, inventory(installation, revision="b" * 64)),
                       now=now + timedelta(seconds=1))
        assert len([r for r in view.list(principal, now=now + timedelta(seconds=1))
                    if r["executor_kind"] == "workstation"]) == 1


def test_overview_falls_back_to_native_without_changing_legacy_api(devices):
    engine, principal, _, device_id, _, installation = devices
    now, instance = datetime.now(UTC), uuid4()
    actor = ActorContext(user_id=principal.grant.authorized_by_user_id, user_display_name="synthetic",
        team_id=None, membership_id=None, role_code="super", data_scope=DataScope.ALL, is_super_account=True)
    with Session(engine) as session:
        service = WorkstationService(session)
        service.register(device_id, WorkstationRegistration(instance_id=instance, app_version="0.6.0"), now=now)
        native = inventory(installation, status="valid", checked_at=now)
        native["shops"][0]["shopName"] = "native snapshot"
        service.report(device_id, report(instance, 1, 1, native), now=now)
        devices_service = DeviceService(session)
        current = next(row for row in devices_service.list_shop_overview(actor) if row.device_id == device_id)
        assert current.shops[0].shop_name == "synthetic"  # Legacy still owns its online view.
        session.get(DeviceRuntime, device_id).last_seen_at = now - timedelta(minutes=2)
        session.commit()
        overview = next(row for row in devices_service.list_shop_overview(actor) if row.device_id == device_id)
        assert overview.shops[0].shop_name == "native snapshot" and overview.available
        assert overview.shops[0].session_status == "valid"
        assert devices_service.get_local_shops(actor, device_id).shops[0].shop_name == "synthetic"
        session.get(WorkstationReadiness, device_id).last_inventory_at = now - timedelta(minutes=6)
        session.commit()
        stale_inventory = next(row for row in devices_service.list_shop_overview(actor) if row.device_id == device_id)
        assert not stale_inventory.available and stale_inventory.shops[0].session_status == "unknown"
        session.get(WorkstationReadiness, device_id).last_seen_at = now - timedelta(minutes=2)
        session.commit()
        offline = next(row for row in devices_service.list_shop_overview(actor) if row.device_id == device_id)
        assert not offline.available and offline.shops[0].shop_name == "native snapshot"
        assert offline.shops[0].session_status == "unknown"


def test_http_authentication_contract_and_scoped_view(devices):
    engine, principal, authorizer, device_id, other_id, installation = devices
    app = create_app()
    def db():
        with Session(engine) as session:
            yield session
    app.dependency_overrides[get_database_session] = db
    config = {"settings": Settings(_env_file=None, application_worker_precheck_enabled=True)}
    app.dependency_overrides[get_settings] = lambda: config["settings"]
    app.dependency_overrides[_precheck_authenticator] = lambda: authorizer
    app.dependency_overrides[_workstation_authenticator] = lambda: authorizer
    instance = uuid4()
    headers = {"Authorization": f"Bearer {fixture_token(device_id)}", "X-Device-ID": str(device_id)}
    with TestClient(app, base_url="https://testserver") as client:
        identity_path = "/api/v1/workstations/identity"
        assert client.get(identity_path).status_code == 401
        assert client.get(identity_path, headers={**headers, "X-Device-ID": str(other_id)}).status_code == 401
        identity = client.get(identity_path, headers=headers)
        assert identity.status_code == 200 and identity.headers["cache-control"] == "no-store"
        assert identity.json() == {"device_id": str(device_id), "device_enabled": True}
        with Session(engine) as session:
            session.get(Device, device_id).enabled = False
            session.commit()
        assert client.get(identity_path, headers=headers).status_code == 404
        with Session(engine) as session:
            session.get(Device, device_id).enabled = True
            session.commit()
        payload = {"instance_id": str(instance), "app_version": "0.6.0-dev.109"}
        assert client.post("/api/v1/workstations/register", json=payload).status_code == 401
        registered = client.post("/api/v1/workstations/register", json=payload, headers=headers)
        assert registered.status_code == 200 and registered.json()["generation"] == 1
        assert registered.headers["cache-control"] == "no-store"
        sent = report(instance, 1, 1, inventory(installation)).model_dump(mode="json", by_alias=True)
        accepted = client.put("/api/v1/workstations/readiness", json=sent, headers=headers)
        assert accepted.status_code == 200 and accepted.json()["duplicate"] is False
        assert client.put("/api/v1/workstations/readiness", json=sent, headers=headers).json()["duplicate"] is True
        application_headers = {"Authorization": "Bearer " + "z" * 48, "X-Application-ID": "pdc-test"}
        path = "/internal/applications/v1/workstations/precheck-device-shops"
        assert client.get(path, headers=application_headers).status_code == 422
        legacy_path = "/internal/applications/v1/worker-prechecks/device-shops"
        legacy = client.get(legacy_path, headers=application_headers)
        assert legacy.status_code == 200 and len(legacy.json()) == 1
        assert legacy.json()[0]["worker_version"] == "0.5.26"
        assert "executor_kind" not in legacy.json()[0]
        for kind in ("worker", "workstation"):
            result = client.get(path, headers=application_headers,
                                params={"device_id": str(device_id), "executor_kind": kind})
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
            assert len(result.json()) == 1 and result.json()[0]["executor_kind"] == kind
            assert "sessionStored" not in result.text and "cookie" not in result.text.lower()
        assert client.get(path, headers=application_headers,
                          params={"device_id": str(other_id), "executor_kind": "workstation"}).json() == []
        params = {"device_id": str(device_id), "executor_kind": "workstation"}
        config["settings"] = Settings(_env_file=None, application_worker_precheck_enabled=False,
                                      application_workstation_precheck_enabled=True)
        assert client.get(legacy_path, headers=application_headers).status_code == 503
        assert len(client.get(path, headers=application_headers, params=params).json()) == 1
        config["settings"] = Settings(_env_file=None, application_worker_precheck_enabled=True,
                                      application_workstation_precheck_enabled=False)
        assert client.get(legacy_path, headers=application_headers).status_code == 200
        assert client.get(path, headers=application_headers, params=params).status_code == 503
        config["settings"] = Settings(_env_file=None, application_worker_precheck_enabled=False)
        assert client.get(path, headers=application_headers, params=params).status_code == 503
        config["settings"] = Settings(_env_file=None, application_worker_precheck_enabled=True)
        assert len(client.get(path, headers=application_headers, params=params).json()) == 1
        with Session(engine) as session:
            session.get(DeviceRuntime, device_id).last_seen_at = datetime.now(UTC) - timedelta(minutes=2)
            session.commit()
        assert client.get(legacy_path, headers=application_headers).json() == []
        assert len(client.get(path, headers=application_headers,
                              params={"device_id": str(device_id), "executor_kind": "workstation"}).json()) == 1
        conflict = client.post("/api/v1/workstations/register",
            json={"instance_id": str(uuid4()), "app_version": "0.6.0"}, headers=headers)
        assert conflict.status_code == 409 and conflict.json()["code"] == "WORKSTATION_INSTANCE_ACTIVE"
        release = client.post("/api/v1/workstations/release",
                              json={"instance_id": str(instance), "generation": 1}, headers=headers)
        assert release.status_code == 204


def test_one_device_maximum_inventory_has_bounded_http_response(devices):
    engine, principal, _, device_id, _, installation = devices
    grant = principal.grant.model_copy(update={"all_precheck_devices": True})
    authorizer = Authorizer(grant)
    instance = uuid4()
    shops = [{"localShopId": "🧪" * 155 + f"{index:05d}",
              "platformShopId": "品" * 155 + f"{index:05d}", "shopName": "店" * 200,
              "platform": "douyin", "sessionStored": True, "sessionRevision": "a" * 64}
             for index in range(500)]
    app = create_app()
    def db():
        with Session(engine) as session:
            yield session
    app.dependency_overrides[get_database_session] = db
    app.dependency_overrides[get_settings] = lambda: Settings(application_worker_precheck_enabled=True)
    app.dependency_overrides[_precheck_authenticator] = lambda: authorizer
    app.dependency_overrides[_workstation_authenticator] = lambda: authorizer
    with TestClient(app, base_url="https://testserver") as client:
        device_headers = {"Authorization": f"Bearer {fixture_token(device_id)}", "X-Device-ID": str(device_id)}
        registration = client.post("/api/v1/workstations/register", headers=device_headers,
                                   json={"instance_id": str(instance), "app_version": "0.6.0"})
        assert registration.status_code == 200
        data = report(instance, 1, 1, {"available": True, "installation_id": str(installation), "shops": shops})
        sent = client.put("/api/v1/workstations/readiness", headers=device_headers,
                          json=data.model_dump(mode="json", by_alias=True))
        assert sent.status_code == 200 and sent.json()["duplicate"] is False
        result = client.get("/internal/applications/v1/workstations/precheck-device-shops",
            headers={"Authorization": "Bearer " + "z" * 48, "X-Application-ID": "pdc-test"},
            params={"device_id": str(device_id), "executor_kind": "workstation"})
        assert result.status_code == 200 and len(result.json()) == 500
        assert len(result.content) < 2 * 1024 * 1024
        assert len({row["local_shop_id"] for row in result.json()}) == 500


def test_one_device_query_with_100000_synthetic_shop_mappings(devices):
    engine, principal, _, device_id, _, installation = devices
    now = datetime.now(UTC)
    grant = principal.grant.model_copy(update={"all_precheck_devices": True})
    authorizer = Authorizer(grant)
    all_principal = ApplicationPrincipal(grant, "synthetic-token")
    template = [{"localShopId": f"local-{index}", "platformShopId": str(100000 + index),
                 "shopName": f"synthetic-{index}", "platform": "douyin", "sessionStored": True,
                 "sessionRevision": "a" * 64} for index in range(500)]
    # Insert only into this disposable Feature database; rollback preserves no test devices.
    with Session(engine) as session:
        team_id = session.get(Device, device_id).team_id
        ids = [uuid4() for _ in range(200)]
        session.add_all([Device(device_id=value, team_id=team_id, display_name="synthetic load", enabled=True)
                         for value in ids])
        session.flush()
        session.add_all([WorkstationReadiness(device_id=value, instance_id=uuid4(), generation=1,
            app_version="0.6.0", registered_at=now, last_seen_at=now, last_sequence=1,
            report_digest="f" * 64, capabilities=[{"skill_id": "douyin.category_schema", "version": "2.0.3"}],
            inventory_available=True, installation_id=installation, shops=template, last_inventory_at=now)
            for value in ids])
        session.flush()
        view = WorkstationPrecheckView(session, WorkerPrecheckService(session, authorizer))
        rows = view.list(all_principal, device_id=ids[73], executor_kind="workstation", now=now)
        assert len(rows) == 500 and {row["device_id"] for row in rows} == {ids[73]}
        assert len({row["local_shop_id"] for row in rows}) == 500
        session.rollback()


def test_operations_discovery_uses_live_workstation_report(devices):
    engine, principal, _, device_id, _, installation = devices
    now, instance = datetime.now(UTC), uuid4()
    actor = ActorContext(user_id=principal.grant.authorized_by_user_id, user_display_name="synthetic",
        team_id=None, membership_id=None, role_code="super", data_scope=DataScope.ALL, is_super_account=True)
    with Session(engine) as session:
        workstation = WorkstationService(session)
        workstation.register(device_id, WorkstationRegistration(instance_id=instance, app_version="0.6.0-dev.111"), now=now)
        inv = inventory(installation, status="valid", checked_at=now)
        inv["shops"][0]["compassSessionVerified"] = True
        request = WorkstationReport.model_validate({"instance_id": instance, "generation": 1, "sequence": 1,
            "capabilities": [{"skill_id": "douyin.compass_selection", "version": "1.1.0"},
                             {"skill_id": "douyin.merchant_products", "version": "1.1.0"}], "inventory": inv})
        workstation.report(device_id, request, now=now)
        devices_service = DeviceService(session)
        device = session.get(Device, device_id)
        assert devices_service.workstation_runtime_reads([device])[device_id].connection_status == "online"
        assert devices_service.get_workstation_local_shops(actor, device_id).shops[0].compass_session_verified is True
        assert {item["skill_id"] for item in devices_service.get_workstation_capabilities(actor, device_id)} == {
            "douyin.compass_selection", "douyin.merchant_products"}
        workstation.require_live_instance(device_id, WorkstationIdentity(instance_id=instance, generation=1))
        with pytest.raises(WorkstationStaleReport):
            workstation.require_live_instance(device_id, WorkstationIdentity(instance_id=uuid4(), generation=1))
        workstation.release(device_id, WorkstationIdentity(instance_id=instance, generation=1))
        assert devices_service.get_workstation_capabilities(actor, device_id) == []
        assert not devices_service.get_workstation_local_shops(actor, device_id).available


def test_downgrade_refuses_to_delete_existing_workstation_data(devices):
    engine, _, _, device_id, _, _ = devices
    with Session(engine) as session:
        WorkstationService(session).register(device_id,
            WorkstationRegistration(instance_id=uuid4(), app_version="0.6.0"))
    env = os.environ.copy()
    env["BACKEND_DATABASE_URL"] = engine.url.render_as_string(hide_password=False)
    result = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "downgrade", "20261129_0061"],
        cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True, text=True, timeout=30)
    expected = ("Workstation reports exist" if engine.url.database == "control_center_feat_rpa_native_readiness"
                else "Software policies must be retained outside the isolated Feature database")
    assert result.returncode != 0 and expected in result.stderr
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    expected_head = ScriptDirectory.from_config(config).get_current_head()
    with Session(engine) as session:
        assert session.get(WorkstationReadiness, device_id) is not None
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == expected_head
