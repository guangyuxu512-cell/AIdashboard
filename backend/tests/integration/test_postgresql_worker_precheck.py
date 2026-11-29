from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import hashlib
import json
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.modules.access.models import Team
from app.modules.devices.models import Device
from app.modules.sessions.application_auth import ApplicationPrincipal, ClientGrant, DeviceShopGrant
from app.modules.tasks.models import Task
from app.modules.users.models import User
from app.modules.workers.models import DeviceRuntime, DeviceSkillCapability, WorkerDeviceCredential
from app.modules.workers.precheck_contract import PrecheckDeliveryAcknowledgement, PrecheckPlatformRetry, PrecheckSubmission, PrecheckTerminal
from app.modules.workers.precheck_contract import PrecheckSignInput, RpaInventoryReport, mapped_shop_id
from app.modules.workers.precheck_models import ApplicationWorkerPrecheck, WorkerRpaShopInventory
from app.modules.workers.precheck_service import PrecheckConflict, PrecheckInvalidResult, PrecheckNotFound, PrecheckPlatformRetryExhausted, PrecheckUnavailable, WorkerPrecheckService, accept_precheck_terminal, acknowledge_product_delivery, product_delivery_context, save_rpa_inventory, session_snapshot_expired, sign_current_precheck
from app.integrations.douyin_signer.schemas import DouyinSignResult


pytestmark = pytest.mark.integration


class StubAuthorizer:
    def __init__(self, grant):
        self.grant = grant

    def authenticate(self, client_id, token):
        assert client_id == self.grant.client_id
        return ApplicationPrincipal(self.grant, token)

    def current_grant(self, client_id):
        assert client_id == self.grant.client_id
        return self.grant


@pytest.fixture
def ready_precheck(postgresql_engine):
    with postgresql_engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT current_database()").scalar_one() in {
            "control_center_feat_worker_capability_precheck", "control_center_feat_worker_direct_result",
            "control_center_feat_worker_saved_session", "control_center_feat_worker_session_failover",
            "control_center_feat_worker_parallel_precheck", "control_center_feat_windows_execution_slim",
            "control_center_feat_worker_category_ops", "control_center_feat_worker_only_v1",
            "control_center_feat_worker_only_v2", "control_center_feat_worker_schedule_resume_v1",
            "control_center_feat_worker_pure_signer_v1", "control_center_feat_retire_selection",
            "control_center_feat_watchdog_reporting"}
    user_id, team_id, device_id, install_id = (uuid4() for _ in range(4))
    now = datetime.now(UTC)
    with Session(postgresql_engine) as session:
        session.add_all([
            User(user_id=user_id, display_name="isolated precheck test", enabled=True, is_super_account=True),
            Team(team_id=team_id, name="isolated precheck test", enabled=True),
        ])
        session.flush()
        session.add(Device(device_id=device_id, team_id=team_id, display_name="precheck", enabled=True))
        session.flush()
        session.add_all([
            DeviceRuntime(device_id=device_id, worker_version="0.5.2", started_at=now, last_seen_at=now, connection_status="online"),
            DeviceSkillCapability(device_id=device_id, skill_id="douyin.category_schema", display_name="test", runtime="python", skill_version="1", classification="internal"),
            WorkerRpaShopInventory(device_id=device_id, installation_id=install_id, available=True, last_discovered_at=now,
                shops=[{"localShopId": "local-1", "platformShopId": "123", "shopName": "fixture", "platform": "douyin", "browserOpen": False, "sessionStored": True}]),
        ])
        session.commit()
    grant = ClientGrant(client_id="pdc-test", token_sha256="a" * 64, authorized_by_user_id=user_id,
                        enabled=True, worker_precheck_enabled=True, device_ids=(device_id,),
                        device_shops=(DeviceShopGrant(device_id=device_id, local_shop_id="local-1", platform_shop_id="123"),))
    principal = ApplicationPrincipal(grant, "synthetic-token")
    yield postgresql_engine, principal, StubAuthorizer(grant), device_id
    with Session(postgresql_engine) as session:
        tasks = session.scalars(select(Task.task_id).where(Task.created_by_user_id == user_id,
                                                           Task.skill_id == "douyin.category_schema")).all()
        session.execute(delete(ApplicationWorkerPrecheck).where(ApplicationWorkerPrecheck.client_id == "pdc-test"))
        session.execute(delete(Task).where(Task.task_id.in_(tasks)))
        session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id == device_id))
        session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id == device_id))
        session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id == device_id))
        session.execute(delete(WorkerDeviceCredential).where(WorkerDeviceCredential.device_id == device_id))
        session.execute(delete(Device).where(Device.device_id == device_id))
        session.execute(delete(Team).where(Team.team_id == team_id))
        session.execute(delete(User).where(User.user_id == user_id))
        session.commit()


def submission(*, product="product-a", revision=1, attempt=1, title="fixture"):
    return PrecheckSubmission.model_validate({"kind": "douyin.category_schema",
        "context": {"product_id": product, "revision": revision, "attempt": attempt},
        "input": {"category_id": "1000005146", "title": title}})


def test_cold_start_postgres_accepts_product_precheck(ready_precheck, tmp_path):
    """A clean application process can dispatch without loading retired APIs."""
    import os
    from pathlib import Path
    import subprocess
    import sys

    engine, principal, _, device_id = ready_precheck
    with Session(engine) as session:
        capability = session.scalar(select(DeviceSkillCapability).where(
            DeviceSkillCapability.device_id == device_id,
            DeviceSkillCapability.skill_id == "douyin.category_schema"))
        capability.skill_version = "2.0.0"
        session.commit()

    code = r'''
import os
import sys
from fastapi.testclient import TestClient
from sqlalchemy import text
from app.main import app
from app.core.config import Settings, get_settings
from app.core.database import get_database_engine
from app.modules.sessions.application_auth import ApplicationPrincipal, ClientGrant
from app.modules.workers.precheck_api import _precheck_authenticator, require_precheck_application

grant = ClientGrant.model_validate_json(sys.stdin.read())
principal = ApplicationPrincipal(grant, "synthetic-token")
class StubAuthorizer:
    def authenticate(self, client_id, token):
        assert client_id == grant.client_id
        return principal

app.dependency_overrides[require_precheck_application] = lambda: principal
app.dependency_overrides[_precheck_authenticator] = lambda: StubAuthorizer()
app.dependency_overrides[get_settings] = lambda: Settings(application_worker_precheck_enabled=True)
engine = get_database_engine()
with engine.connect() as connection:
    assert connection.scalar(text("SELECT current_database()")) == os.environ["TEST_EXPECTED_FEATURE_DB"]

payload = {"kind": "douyin.category_schema", "delivery": "product",
           "context": {"product_id": "cold-start-test", "revision": 1, "attempt": 1},
           "input": {"category_id": "0", "title": "fixture", "operation": "predict",
                     "image_url": "https://image.test/example.jpg"}}
client = TestClient(app)
try:
    first = client.post("/internal/applications/v1/worker-prechecks", json=payload)
    second = client.post("/internal/applications/v1/worker-prechecks", json=payload)
    assert first.status_code == second.status_code == 202
    assert first.json()["task_id"] == second.json()["task_id"]
finally:
    client.close()
'''
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    env["BACKEND_DATABASE_URL"] = engine.url.render_as_string(hide_password=False)
    env["TEST_EXPECTED_FEATURE_DB"] = engine.url.database
    result = subprocess.run([sys.executable, "-c", code], input=principal.grant.model_dump_json(),
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=40, check=False)
    assert result.returncode == 0, "cold-start PostgreSQL precheck submission failed"


def test_controlled_context_allows_only_one_product_revision(ready_precheck):
    engine, _, auth, _ = ready_precheck
    auth.grant = ClientGrant.model_validate({**auth.grant.model_dump(),
        "precheck_context": {"product_id": "product-a", "revision": 1}})
    principal = ApplicationPrincipal(auth.grant, "synthetic-token")
    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        for candidate in (submission(product="product-b"), submission(revision=2)):
            with pytest.raises(PrecheckUnavailable):
                service.submit(principal, candidate)
            session.rollback()
        task = service.submit(principal, submission())
        assert service.submit(principal, submission(attempt=2)).task_id == task.task_id
        assert len(session.scalars(select(ApplicationWorkerPrecheck)).all()) == 1


def test_device_rename_preserves_precheck_identity_and_inflight_result(ready_precheck):
    from app.modules.access.contracts import ActorContext
    from app.modules.access.enums import DataScope
    from app.modules.devices.schemas import DeviceUpdate
    from app.modules.devices.service import DeviceService
    from app.modules.tasks.service import TaskService
    from app.modules.workers.service import WorkerPrincipal

    engine, principal, auth, device_id = ready_precheck
    actor = ActorContext(user_id=principal.grant.authorized_by_user_id, user_display_name='test', team_id=None,
                         membership_id=None, role_code='super', data_scope=DataScope.ALL, is_super_account=True)
    with Session(engine) as session:
        precheck = WorkerPrecheckService(session, auth)
        task = precheck.submit(principal, submission(product='rename-test'))
        assert task.target_device_id == device_id
        DeviceService(session).update(actor, device_id, DeviceUpdate(display_name='renamed-device'))
        assert precheck.submit(principal, submission(product='rename-test', attempt=2)).task_id == task.task_id
        assert len(DeviceService(session).get_local_shops(actor, device_id).shops) == 1
        claimed = TaskService(session).claim_with_context(WorkerPrincipal(device_id=device_id), precheck_only=True)
        assert claimed is not None and claimed.task.task_id == task.task_id
        result = {'kind':'douyin.category_schema', 'category_id':'1000005146', 'device_id':str(device_id),
                  'local_shop_id':'local-1', 'platform_shop_id':'123', 'http_status':200, 'platform_code':0, 'items':[]}
        assert accept_precheck_terminal(session, device_id, task.task_id,
                                        PrecheckTerminal(status='success', result=result)).status == 'success'


def test_context_revocation_is_rechecked_before_task_insert(ready_precheck):
    engine, principal, auth, _ = ready_precheck
    original = auth.grant
    restricted = ClientGrant.model_validate({**original.model_dump(),
        "precheck_context": {"product_id": "another-product", "revision": 1}})
    calls = []

    class ChangingAuthorizer(StubAuthorizer):
        def authenticate(self, client_id, token):
            calls.append(1)
            return ApplicationPrincipal(original if len(calls) == 1 else restricted, token)

    with Session(engine) as session:
        with pytest.raises(PrecheckUnavailable):
            WorkerPrecheckService(session, ChangingAuthorizer(original)).submit(principal, submission())
        session.rollback()
        assert len(calls) == 2
        assert session.scalars(select(ApplicationWorkerPrecheck)).all() == []


def test_all_online_workers_join_rotation_and_excluded_test_device_stays_out(ready_precheck):
    engine, principal, auth, original_device = ready_precheck
    extra_devices = [uuid4() for _ in range(4)]
    excluded_device, later_device = uuid4(), uuid4()
    created_devices = [*extra_devices, excluded_device, later_device]
    with Session(engine) as session:
        team_id = session.get(Device, original_device).team_id
        user_id = principal.grant.authorized_by_user_id
    grant = ClientGrant.model_validate({**auth.grant.model_dump(), "all_precheck_devices": True,
                                         "excluded_precheck_devices": [excluded_device]})
    auth.grant = grant
    principal = ApplicationPrincipal(grant, "synthetic-token")
    now = datetime.now(UTC)

    def add_device(session, device_id):
        session.add(Device(device_id=device_id, team_id=team_id, display_name="parallel fixture", enabled=True))
        session.flush()
        session.add_all([
            DeviceRuntime(device_id=device_id, worker_version="0.5.5", started_at=now,
                          last_seen_at=now, connection_status="online"),
            DeviceSkillCapability(device_id=device_id, skill_id="douyin.category_schema",
                display_name="fixture", runtime="python", skill_version="1", classification="internal"),
            WorkerRpaShopInventory(device_id=device_id, installation_id=uuid4(), available=True,
                last_discovered_at=now, shops=[{"localShopId": "local", "platformShopId": str(device_id),
                    "shopName": "fixture", "platform": "douyin", "sessionStored": True,
                    "sessionRevision": "a" * 64}]),
        ])

    try:
        with Session(engine) as session:
            for device_id in [*extra_devices, excluded_device]:
                add_device(session, device_id)
            session.commit()
            service = WorkerPrecheckService(session, auth)
            targets = [service.submit(principal, submission(product=f"parallel-{i}")).target_device_id for i in range(25)]
            assert set(targets) == {original_device, *extra_devices}
            assert all(targets.count(device_id) == 5 for device_id in set(targets))
            assert excluded_device not in targets
            add_device(session, later_device)
            session.commit()
            next_task = service.submit(principal, submission(product="new-online-device"))
            assert next_task.target_device_id == later_device
            assert not WorkerPrecheckService._authorized_shop(grant, excluded_device, "local", "shop")
    finally:
        with Session(engine) as session:
            session.execute(delete(ApplicationWorkerPrecheck).where(ApplicationWorkerPrecheck.client_id == "pdc-test"))
            session.execute(delete(Task).where(Task.created_by_user_id == user_id, Task.skill_id == "douyin.category_schema"))
            session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id.in_(created_devices)))
            session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id.in_(created_devices)))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id.in_(created_devices)))
            session.execute(delete(Device).where(Device.device_id.in_(created_devices)))
            session.commit()


def test_device_shop_directory_preserves_authorized_mappings_and_legacy_list(ready_precheck):
    engine, principal, auth, first = ready_precheck
    second, excluded = uuid4(), uuid4()
    now = datetime.now(UTC)
    with Session(engine) as session:
        team_id = session.get(Device, first).team_id
        session.get(DeviceSkillCapability, (first, "douyin.category_schema")).skill_version = "2.0.3"
        for device_id in (second, excluded):
            session.add(Device(device_id=device_id, team_id=team_id, display_name="directory test", enabled=True))
            session.flush()
            session.add_all([
                DeviceRuntime(device_id=device_id, worker_version="0.5.26", started_at=now,
                              last_seen_at=now, connection_status="online"),
                DeviceSkillCapability(device_id=device_id, skill_id="douyin.category_schema",
                                      display_name="fixture", runtime="python", skill_version="2.0.3",
                                      classification="internal"),
                WorkerRpaShopInventory(device_id=device_id, installation_id=uuid4(), available=True,
                    last_discovered_at=now, shops=[{"localShopId": "local-2", "platformShopId": "123",
                        "shopName": "same shop", "platform": "douyin", "sessionStored": True,
                        "sessionStatus": "valid", "sessionRevision": "a" * 64}]),
            ])
        session.commit()
    grant = ClientGrant.model_validate({**auth.grant.model_dump(), "all_precheck_devices": True,
                                        "excluded_precheck_devices": [excluded]})
    auth.grant = grant
    principal = ApplicationPrincipal(grant, "synthetic-token")
    try:
        with Session(engine) as session:
            service = WorkerPrecheckService(session, auth)
            mappings = service.available_device_shops(principal)
            assert {row["device_id"] for row in mappings} == {first, second}
            assert all(row["platform_shop_id"] == "123" for row in mappings)
            assert all("cookie" not in row and "session" not in row for row in mappings)
            assert {row["local_shop_id"] for row in mappings} == {"local-1", "local-2"}
            shops = service.available_shops(principal)
            assert len(shops) == 1
            assert shops[0] == {"shop_id": mapped_shop_id("123"), "display_name": "same shop",
                                "platform": "douyin", "session_status": "valid"}
    finally:
        with Session(engine) as session:
            session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id.in_([second, excluded])))
            session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id.in_([second, excluded])))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id.in_([second, excluded])))
            session.execute(delete(Device).where(Device.device_id.in_([second, excluded])))
            session.commit()


def test_legacy_inflight_count_waits_for_receipt_and_excludes_terminal(ready_precheck):
    engine, principal, auth, device = ready_precheck
    with Session(engine) as session:
        session.get(DeviceSkillCapability, (device, "douyin.category_schema")).skill_version = "2.0.3"
        session.get(DeviceRuntime, device).worker_version = "0.5.26"
        session.commit()
        service = WorkerPrecheckService(session, auth)
        assert service.legacy_inflight_count(principal) == 0
        task = service.submit(principal, submission())
        assert service.legacy_inflight_count(principal) == 1
        task.status = "running"
        session.commit()
        assert service.legacy_inflight_count(principal) == 1
        task.status = "lost"
        session.commit()
        assert service.legacy_inflight_count(principal) == 1
        task.status = "success"
        session.commit()
        assert service.legacy_inflight_count(principal) == 0


def test_direct_delivery_requires_new_worker_and_central_keeps_only_receipt(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        runtime = session.get(DeviceRuntime, device_id)
        runtime.worker_version = "0.5.0"
        session.commit()
        service = WorkerPrecheckService(session, auth)
        direct = submission().model_copy(update={"delivery": "product"})
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, direct)
        session.rollback()
        runtime = session.get(DeviceRuntime, device_id)
        runtime.worker_version = "0.5.1"
        session.commit()
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, direct)
        session.rollback()
        runtime = session.get(DeviceRuntime, device_id)
        runtime.worker_version = "0.5.2"
        session.commit()
        task = service.submit(principal, direct)
        task.status = "running"
        session.commit()
        context = product_delivery_context(session, auth, device_id, task.task_id)
        assert context["product_id"] == "product-a" and context["revision"] == 1
        with pytest.raises(PrecheckNotFound):
            product_delivery_context(session, auth, uuid4(), task.task_id)
        with pytest.raises(PrecheckNotFound):
            accept_precheck_terminal(session, device_id, task.task_id, PrecheckTerminal(status="success", result={}))
        ack = PrecheckDeliveryAcknowledgement(status="success", payload_sha256="a" * 64)
        assert acknowledge_product_delivery(session, device_id, task.task_id, ack).result_json == {"delivery_sha256": "a" * 64}
        assert acknowledge_product_delivery(session, device_id, task.task_id, ack).status == "success"
        with pytest.raises(PrecheckConflict):
            acknowledge_product_delivery(session, device_id, task.task_id,
                PrecheckDeliveryAcknowledgement(status="success", payload_sha256="b" * 64))


def test_central_result_preserves_supported_per_unit_bounds(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        task = service.submit(principal, submission(product="unit-rule-central"))
        task.status = "running"
        session.commit()
        rules = [{"unit_id": 6, "min": 1, "max": 1825},
                 {"unit_id": 7, "min": 0.033, "max": 60.833},
                 {"unit_id": 10, "min": 0.003, "max": 5.069}]
        result = {"kind": "douyin.category_schema", "category_id": task.input_json["category_id"],
                  "device_id": str(device_id), "local_shop_id": task.input_json["local_shop_id"],
                  "platform_shop_id": task.input_json["platform_shop_id"], "http_status": 200, "platform_code": 0,
                  "items": [{"id": "2988", "required": False, "additions": {"ui_type": "measure",
                      "measure_templates": [{"template_id": 182, "value_modules": [{"module_id": 432,
                          "value_required": True, "validate_rule": {"unit_rules": rules}}]}]}}]}
        terminal = PrecheckTerminal(status="success", result=result)
        accepted = accept_precheck_terminal(session, device_id, task.task_id, terminal)
        actual = accepted.result_json["items"][0]["additions"]["measure_templates"][0]["value_modules"][0]
        assert actual["validate_rule"]["unit_rules"] == rules
        assert accepted.result_json["items"][0]["required"] is False and actual["value_required"] is True
        assert accept_precheck_terminal(session, device_id, task.task_id, terminal).status == "success"


def test_direct_context_checks_real_worker_credential(ready_precheck):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core.config import Settings, get_settings
    from app.core.database import get_database_session
    from app.core.exceptions import install_exception_handlers
    from app.modules.workers import precheck_api
    from app.modules.workers.service import WorkerService

    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        session.get(DeviceRuntime, device_id).worker_version = "0.5.2"
        session.commit()
        token = WorkerService(session).issue_token(device_id)
        task = WorkerPrecheckService(session, auth).submit(principal, submission().model_copy(update={"delivery": "product"}))
        task.status = "running"
        session.commit()
        task_id = task.task_id
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(precheck_api.worker_router)
    app.dependency_overrides[get_settings] = lambda: Settings(application_worker_precheck_enabled=True)
    app.dependency_overrides[precheck_api._precheck_authenticator] = lambda: auth

    def database():
        with Session(engine) as session:
            yield session
    app.dependency_overrides[get_database_session] = database
    path = f"/api/v1/worker/tasks/{task_id}/precheck-delivery-context"
    with TestClient(app, base_url="https://integration.test") as client:
        good = client.get(path, headers={"Authorization": f"Bearer {token}", "X-Device-ID": str(device_id)})
        assert good.status_code == 200 and good.json()["product_id"] == "product-a"
        assert good.headers["cache-control"] == "no-store" and token not in good.text
        assert client.get(path, headers={"Authorization": "Bearer synthetic-rpa-readonly", "X-Device-ID": str(device_id)}).status_code == 401
        assert client.get(path, headers={"Authorization": f"Bearer {token}", "X-Device-ID": str(uuid4())}).status_code == 401


def test_concurrent_claim_reuses_one_task_and_checks_changed_request(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    barrier = Barrier(4)

    def create(attempt):
        with Session(engine) as session:
            barrier.wait()
            return WorkerPrecheckService(session, auth).submit(principal, submission(attempt=attempt)).task_id

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(create, range(1, 5)))
    assert len(set(ids)) == 1
    with Session(engine) as session:
        runtime = session.get(DeviceRuntime, device_id)
        runtime.connection_status = "offline"
        session.commit()
        service = WorkerPrecheckService(session, auth)
        assert service.submit(principal, submission(attempt=5)).task_id == ids[0]
        with pytest.raises(PrecheckConflict):
            service.submit(principal, submission(title="different"))
        session.rollback()
        assert len(session.scalars(select(ApplicationWorkerPrecheck)).all()) == 1


def test_lost_result_replay_large_payload_and_revision_fence(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        task = service.submit(principal, submission())
        task_id = task.task_id
        task.status = "lost"
        session.commit()
        result = {"kind": "douyin.category_schema", "category_id": "1000005146",
                  "device_id": str(device_id), "local_shop_id": "local-1", "platform_shop_id": "123",
                  "http_status": 200, "platform_code": 0,
                  "items": [{"id": 1, "options": [{"id": i, "name": "颜色" * 8} for i in range(2000)]}]}
        data = PrecheckTerminal(status="success", result=result)
        with pytest.raises(PrecheckNotFound):
            accept_precheck_terminal(session, uuid4(), task_id, data)
        assert accept_precheck_terminal(session, device_id, task_id, data).result_json == result
        assert accept_precheck_terminal(session, device_id, task_id, data).status == "success"
        assert service.get(principal, task_id).result_json["items"][0]["options"][-1]["id"] == 1999
        bad = dict(result, cookies="must-not-persist")
        with pytest.raises(PrecheckInvalidResult):
            accept_precheck_terminal(session, device_id, task_id, PrecheckTerminal(status="success", result=bad))

        old = service.submit(principal, submission(product="another", revision=1))
        old_id = old.task_id
        old.status = "lost"
        session.commit()
        service.submit(principal, submission(product="another", revision=2))
        with pytest.raises(PrecheckConflict):
            accept_precheck_terminal(session, device_id, old_id, data)


def test_signer_is_scoped_to_current_device_and_task(ready_precheck):
    engine, principal, auth, device_id = ready_precheck

    class Signer:
        requests = []

        def sign(self, request):
            self.requests.append(request)
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)

    signer = Signer()
    headers = PrecheckSignInput(cookie="session=synthetic-cookie", user_agent="synthetic-agent")
    with pytest.raises(ValidationError):
        PrecheckSignInput.model_validate({"cookie": "synthetic-cookie", "user_agent": "test",
                                          "url": "https://wrong.invalid/path"})
    with Session(engine) as session:
        task = WorkerPrecheckService(session, auth).submit(principal, submission())
        task.status = "running"
        task.lease_until = datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        with pytest.raises(PrecheckNotFound):
            sign_current_precheck(session, auth, signer, uuid4(), task.task_id, headers)
        assert signer.requests == []
        signed = sign_current_precheck(session, auth, signer, device_id, task.task_id, headers)
        assert signed["url"].startswith("https://fxg.jinritemai.com/product/tproduct/getSchema?")
        assert len(signer.requests) == 1
        assert signer.requests[0].cookie.get_secret_value() == "session=synthetic-cookie"
        assert "synthetic-cookie" not in str(task.input_json)
        task.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
        with pytest.raises(PrecheckNotFound):
            sign_current_precheck(session, auth, signer, device_id, task.task_id, headers)
        assert len(signer.requests) == 1


def test_parallel_pure_signing_keeps_each_authorized_session_separate(ready_precheck):
    from urllib.parse import parse_qs, urlsplit
    from app.integrations.douyin_signer.pure_client import PureDouyinSigner

    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        task = WorkerPrecheckService(session, auth).submit(principal, submission())
        task.status = "running"
        task.lease_until = datetime.now(UTC) + timedelta(minutes=5)
        session.commit()
        task_id = task.task_id

    def sign(index):
        headers = PrecheckSignInput(cookie=f"session=synthetic; msToken=synthetic-{index}",
                                    user_agent=f"synthetic-agent-{index}")
        with Session(engine) as session:
            result = sign_current_precheck(session, auth, PureDouyinSigner(), device_id, task_id, headers)
        query = parse_qs(urlsplit(result["url"]).query)
        return query.get("msToken") == [f"synthetic-{index}"] and bool(query.get("a_bogus"))

    with ThreadPoolExecutor(max_workers=75) as pool:
        assert all(pool.map(sign, range(75)))


@pytest.mark.parametrize(("operation", "path", "method"), [
    ("tree", "/product/tproduct/categoryOptionsN", "GET"),
    ("search", "/product/tproduct/searchCategoryN", "GET"),
    ("predict", "/product/tproduct/predictCategoryN", "POST"),
])
def test_category_operations_require_updated_capability_and_freeze_the_target(ready_precheck, operation, path, method):
    engine, principal, auth, device_id = ready_precheck

    class Signer:
        def sign(self, request):
            assert request.method == method and path in request.full_url
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)

    request_input = {"category_id": "0", "title": "商品", "operation": operation,
                     "shop_id": str(mapped_shop_id("123"))}
    if operation == "predict":
        request_input["image_url"] = "https://image.test/example.jpg"
    payload = PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": "product",
        "context": {"product_id": "product-category", "revision": 1, "attempt": 1}, "input": request_input})
    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        assert service.available_shops(principal) == []
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, payload)
        session.rollback()
        capability = session.scalar(select(DeviceSkillCapability).where(DeviceSkillCapability.device_id == device_id,
                                           DeviceSkillCapability.skill_id == "douyin.category_schema"))
        capability.skill_version = "2.0.0"
        session.commit()
        assert [item["shop_id"] for item in service.available_shops(principal)] == [mapped_shop_id("123")]
        task = service.submit(principal, payload)
        assert task.input_json["operation"] == operation and task.input_json["local_shop_id"] == "local-1"
        task.status, task.lease_until = "running", datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        signed = sign_current_precheck(session, auth, Signer(), device_id, task.task_id,
                                      PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))
        assert set(signed) == {"url", "body"} and path in signed["url"]
        context = product_delivery_context(session, auth, device_id, task.task_id, protocol_v2=True, protocol_v3=True)
        assert context["operation"] == operation


def test_full_tree_requires_new_capability_without_changing_legacy_tree(ready_precheck):
    from urllib.parse import parse_qs, urlsplit

    engine, principal, auth, device_id = ready_precheck

    class Signer:
        def sign(self, request):
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)

    def request(name, full=False):
        return PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": "product",
            "context": {"product_id": name, "revision": 1, "attempt": 1},
            "input": {"category_id": "1000005081", "title": "商品", "operation": "tree",
                      "shop_id": str(mapped_shop_id("123")), **({"full_category_tree": True} if full else {})}})

    def sign(session, task):
        task.status, task.lease_until = "running", datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        value = sign_current_precheck(session, auth, Signer(), device_id, task.task_id,
                                      PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))
        return parse_qs(urlsplit(value["url"]).query)["display_all"]

    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.0"
        session.commit()
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, request("full-old", True))
        session.rollback()
        old = service.submit(principal, request("legacy-old"))
        assert sign(session, old) == ["0"]
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.1"
        session.commit()
        current = service.submit(principal, request("full-new", True))
        assert current.input_json["_full_category_tree"] is True
        assert sign(session, current) == ["1"]
        legacy = service.submit(principal, request("legacy-new"))
        assert sign(session, legacy) == ["0"]
        capability.skill_version = "2.0.0"
        session.commit()
        with pytest.raises(PrecheckUnavailable):
            sign_current_precheck(session, auth, Signer(), device_id, current.task_id,
                                  PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))


def test_schema_metadata_requires_new_capability_without_breaking_legacy_precheck(ready_precheck):
    engine, principal, auth, device_id = ready_precheck

    class Signer:
        def sign(self, request):
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)

    def request(name, enhanced=False):
        return PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": "product",
            "context": {"product_id": name, "revision": 1, "attempt": 1},
            "input": {"category_id": "1000010274", "title": "商品",
                      **({"require_schema_metadata": True} if enhanced else {})}})

    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.0"
        session.commit()
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, request("schema-old-required", True))
        session.rollback()
        legacy = service.submit(principal, request("schema-old-legacy"))
        legacy.status, legacy.lease_until = "running", datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        signed = sign_current_precheck(session, auth, Signer(), device_id, legacy.task_id,
                                      PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))
        assert "/product/tproduct/getSchema" in signed["url"]
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.1"
        session.commit()
        current = service.submit(principal, request("schema-new-required", True))
        assert current.input_json["_require_schema_metadata"] is True
        current.status, current.lease_until = "running", datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        signed = sign_current_precheck(session, auth, Signer(), device_id, current.task_id,
                                      PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))
        assert "/product/tproduct/getSchema" in signed["url"]
        capability.skill_version = "2.0.0"
        session.commit()
        with pytest.raises(PrecheckUnavailable):
            sign_current_precheck(session, auth, Signer(), device_id, current.task_id,
                                  PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))


def test_schema_hints_are_gated_without_changing_existing_requests(ready_precheck):
    engine, principal, auth, device_id = ready_precheck

    class Signer:
        calls = 0
        def sign(self, request):
            self.calls += 1
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)

    def request(name, **extra):
        return PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": "product",
            "context": {"product_id": name, "revision": 1, "attempt": 1},
            "input": {"category_id": "1000010274", "title": "商品", **extra}})

    def sign(session, signer, task):
        task.status, task.lease_until = "running", datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        return sign_current_precheck(session, auth, signer, device_id, task.task_id,
                                     PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))

    with Session(engine) as session:
        service, signer = WorkerPrecheckService(session, auth), Signer()
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.1"
        session.commit()
        legacy = service.submit(principal, request("hints-legacy"))
        assert "_require_schema_hints" not in legacy.input_json
        assert service.submit(principal, request("hints-legacy", require_schema_hints=False)).task_id == legacy.task_id
        with pytest.raises(PrecheckConflict):
            service.submit(principal, request("hints-legacy", require_schema_hints=True))
        session.rollback()
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, request("hints-old-worker", require_schema_hints=True))
        session.rollback()
        # The existing enhanced schema and full-tree capability remain at 2.0.1.
        metadata = service.submit(principal, request("hints-old-metadata", require_schema_metadata=True))
        tree = service.submit(principal, request("hints-old-tree", operation="tree", full_category_tree=True))
        assert metadata.input_json["_require_schema_metadata"] is True
        assert tree.input_json["_full_category_tree"] is True
        assert "/product/tproduct/getSchema" in sign(session, signer, metadata)["url"]
        assert "/product/tproduct/categoryOptionsN" in sign(session, signer, tree)["url"]
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.2"
        session.commit()
        upgraded = service.submit(principal, request("hints-new-worker", require_schema_hints=True))
        assert upgraded.input_json["_require_schema_hints"] is True
        assert "/product/tproduct/getSchema" in sign(session, signer, upgraded)["url"]
        signed_calls = signer.calls
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        assert capability.skill_version == "2.0.2"
        # Simulate a later report arriving through a different request/session.
        # Signing must not reuse this session's stale 2.0.2 identity-map entry.
        with Session(engine) as other:
            other.get(DeviceSkillCapability, (device_id, "douyin.category_schema")).skill_version = "2.0.1"
            other.commit()
        with pytest.raises(PrecheckUnavailable):
            sign_current_precheck(session, auth, signer, device_id, upgraded.task_id,
                                  PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))
        assert signer.calls == signed_calls
        assert capability.skill_version == "2.0.1"
        # Repeated submissions of an already assigned task remain idempotent;
        # the signing guard, rather than a replacement task, blocks downgrade.
        assert service.submit(principal, request("hints-new-worker", require_schema_hints=True)).task_id == upgraded.task_id
        assert "/product/tproduct/getSchema" in sign(session, signer, legacy)["url"]


def test_schema_unit_rules_gate_preserves_legacy_idempotency_and_rechecks_before_signing(ready_precheck):
    engine, principal, auth, device_id = ready_precheck

    class Signer:
        calls = 0
        def sign(self, request):
            self.calls += 1
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)

    def request(name, **extra):
        return PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": "product",
            "context": {"product_id": name, "revision": 1, "attempt": 1},
            "input": {"category_id": "1000009182", "title": "商品", **extra}})

    def sign(session, signer, task):
        task.status, task.lease_until = "running", datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        return sign_current_precheck(session, auth, signer, device_id, task.task_id,
                                     PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))

    with Session(engine) as session:
        service, signer = WorkerPrecheckService(session, auth), Signer()
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.2"
        session.commit()
        legacy = service.submit(principal, request("unit-rules-legacy", require_schema_hints=True))
        assert "_require_schema_unit_rules" not in legacy.input_json
        assert service.submit(principal, request("unit-rules-legacy", require_schema_hints=True,
                                                require_schema_unit_rules=False)).task_id == legacy.task_id
        with pytest.raises(PrecheckConflict):
            service.submit(principal, request("unit-rules-legacy", require_schema_hints=True,
                                              require_schema_unit_rules=True))
        session.rollback()
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, request("unit-rules-old-worker", require_schema_unit_rules=True))
        session.rollback()
        assert "/product/tproduct/getSchema" in sign(session, signer, legacy)["url"]
        capability = session.get(DeviceSkillCapability, (device_id, "douyin.category_schema"))
        capability.skill_version = "2.0.3"
        session.commit()
        upgraded = service.submit(principal, request("unit-rules-new-worker", require_schema_hints=True,
                                                      require_schema_unit_rules=True))
        assert upgraded.input_json["_require_schema_hints"] is True
        assert upgraded.input_json["_require_schema_unit_rules"] is True
        assert "/product/tproduct/getSchema" in sign(session, signer, upgraded)["url"]
        signed_calls = signer.calls
        with Session(engine) as other:
            other.get(DeviceSkillCapability, (device_id, "douyin.category_schema")).skill_version = "2.0.2"
            other.commit()
        with pytest.raises(PrecheckUnavailable):
            sign_current_precheck(session, auth, signer, device_id, upgraded.task_id,
                                  PrecheckSignInput(cookie="session=synthetic", user_agent="synthetic-agent"))
        assert signer.calls == signed_calls
        assert service.submit(principal, request("unit-rules-new-worker", require_schema_hints=True,
                                                 require_schema_unit_rules=True)).task_id == upgraded.task_id
        assert "/product/tproduct/getSchema" in sign(session, signer, legacy)["url"]


def test_schema_hints_select_only_an_authorized_online_202_worker(ready_precheck):
    engine, principal, auth, first_device = ready_precheck
    second_device, now = uuid4(), datetime.now(UTC)
    request = PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": "product",
        "context": {"product_id": "hints-devices", "revision": 1, "attempt": 1},
        "input": {"category_id": "1000010274", "title": "商品", "require_schema_hints": True}})
    try:
        with Session(engine) as session:
            capability = session.get(DeviceSkillCapability, (first_device, "douyin.category_schema"))
            capability.skill_version = "2.0.1"
            session.add(Device(device_id=second_device, team_id=session.get(Device, first_device).team_id,
                               display_name="second worker", enabled=True))
            session.flush()
            session.add_all([
                DeviceRuntime(device_id=second_device, worker_version="0.5.2", started_at=now,
                              last_seen_at=now, connection_status="online"),
                DeviceSkillCapability(device_id=second_device, skill_id="douyin.category_schema",
                    display_name="test", runtime="python", skill_version="2.0.2", classification="internal"),
                WorkerRpaShopInventory(device_id=second_device, installation_id=uuid4(), available=True,
                    last_discovered_at=now, shops=[{"localShopId": "local-2", "platformShopId": "456",
                        "shopName": "fixture", "platform": "douyin", "sessionStored": True}]),
            ])
            session.commit()
            with pytest.raises(PrecheckUnavailable):
                WorkerPrecheckService(session, auth).submit(principal, request)
            session.rollback()
            grant = auth.grant.model_copy(update={"device_ids": (first_device, second_device),
                "all_mapped_shops": (first_device, second_device), "device_shops": ()})
            authorized, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
            runtime = session.get(DeviceRuntime, second_device)
            runtime.connection_status = "offline"
            session.commit()
            with pytest.raises(PrecheckUnavailable):
                WorkerPrecheckService(session, authorized).submit(principal, request)
            session.rollback()
            runtime = session.get(DeviceRuntime, second_device)
            runtime.connection_status = "online"
            session.commit()
            task = WorkerPrecheckService(session, authorized).submit(principal, request)
            assert task.target_device_id == second_device and task.input_json["platform_shop_id"] == "456"
    finally:
        with Session(engine) as session:
            ids = list(session.scalars(select(Task.task_id).where(
                Task.created_by_user_id == auth.grant.authorized_by_user_id, Task.skill_id == "douyin.category_schema")))
            session.execute(delete(ApplicationWorkerPrecheck).where(ApplicationWorkerPrecheck.client_id == "pdc-test"))
            session.execute(delete(Task).where(Task.task_id.in_(ids)))
            session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id == second_device))
            session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id == second_device))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id == second_device))
            session.execute(delete(Device).where(Device.device_id == second_device))
            session.commit()


def test_safe_string_business_code_survives_failure_and_replay(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        task = WorkerPrecheckService(session, auth).submit(principal, submission())
        task.status = "running"
        task.lease_until = datetime.now(UTC) + timedelta(minutes=1)
        session.commit()
        result = {"kind": "douyin.category_schema", "category_id": "1000005146",
                  "device_id": str(device_id), "local_shop_id": "local-1", "platform_shop_id": "123",
                  "http_status": 200, "platform_code": "TEST_600.2-A",
                  "error_stage": "platform", "safe_error_code": "PLATFORM_BUSINESS_REJECTED"}
        data = PrecheckTerminal(status="failed", result=result,
                                error_code="PLATFORM_BUSINESS_REJECTED", error_message="safe")
        assert accept_precheck_terminal(session, device_id, task.task_id, data).result_json["platform_code"] == "TEST_600.2-A"
        assert accept_precheck_terminal(session, device_id, task.task_id, data).status == "failed"


def test_all_mapped_shops_rotate_with_saved_sessions_without_open_browsers(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    grant = auth.grant.model_copy(update={"all_mapped_shops": (device_id,), "device_shops": ()})
    auth, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [*inventory.shops,
            {"localShopId": "local-2", "platformShopId": "456", "shopName": "second", "platform": "douyin", "browserOpen": False, "sessionStored": True},
            {"localShopId": "local-3", "platformShopId": "789", "shopName": "no session", "platform": "douyin", "browserOpen": True, "sessionStored": False}]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        assigned = []
        for index in range(4):
            task = service.submit(principal, submission(product=f"rotation-{index}"))
            assigned.append(task.input_json["local_shop_id"])
            task.status = "success"
            session.commit()
        assert assigned == ["local-1", "local-2", "local-1", "local-2"]
        # A newly saved local shop appears through the next inventory report,
        # not through a central shop record or a new application grant.
        inventory.shops = [*inventory.shops,
            {"localShopId": "local-4", "platformShopId": "000", "shopName": "new", "platform": "douyin", "browserOpen": False, "sessionStored": True}]
        session.commit()
        assert service.submit(principal, submission(product="new-shop")).input_json["local_shop_id"] == "local-4"
        assert not service._authorized_shop(grant, uuid4(), "local-4", "000")


def test_twenty_available_shops_fill_five_groups_of_three(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    grant = auth.grant.model_copy(update={"all_mapped_shops": (device_id,), "device_shops": ()})
    auth, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{"localShopId": f"local-{index}", "platformShopId": f"platform-{index}",
                            "shopName": "fixture", "platform": "douyin", "sessionStored": True}
                           for index in range(20)]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        assignments = [service.submit(principal, submission(product=f"fill-{index}"))
                       for index in range(15)]
        counts = {}
        for task in assignments:
            shop = task.input_json["local_shop_id"]
            counts[shop] = counts.get(shop, 0) + 1
        assert len(counts) == 5 and set(counts.values()) == {3}
        # The next rotation uses a different shop rather than queuing forever
        # behind the first five.
        following = service.submit(principal, submission(product="fill-next"))
        assert following.input_json["local_shop_id"] not in counts


def test_concurrent_distinct_products_rotate_across_saved_shops(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    grant = auth.grant.model_copy(update={"all_mapped_shops": (device_id,), "device_shops": ()})
    auth, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [*inventory.shops, {"localShopId": "local-2", "platformShopId": "456",
            "shopName": "second", "platform": "douyin", "browserOpen": False, "sessionStored": True}]
        session.commit()
    barrier = Barrier(4)

    def create(index):
        with Session(engine) as session:
            barrier.wait()
            return WorkerPrecheckService(session, auth).submit(principal, submission(product=f"parallel-{index}")).input_json["local_shop_id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assigned = list(pool.map(create, range(4)))
    assert assigned.count("local-1") == 2
    assert assigned.count("local-2") == 2


def test_devices_balance_work_and_prefer_distinct_platform_shops(ready_precheck):
    engine, _, auth, first_device = ready_precheck
    extra_devices = [uuid4() for _ in range(4)]
    devices = [first_device, *extra_devices]
    now = datetime.now(UTC)
    try:
        with Session(engine) as session:
            team_id = session.get(Device, first_device).team_id
            for index, device_id in enumerate(devices):
                if device_id != first_device:
                    session.add(Device(device_id=device_id, team_id=team_id,
                                       display_name=f"worker-{index}", enabled=True))
                    session.flush()
                    session.add_all([
                        DeviceRuntime(device_id=device_id, worker_version="0.5.2", started_at=now,
                                      last_seen_at=now, connection_status="online"),
                        DeviceSkillCapability(device_id=device_id, skill_id="douyin.category_schema",
                                              display_name="test", runtime="python", skill_version="1",
                                              classification="internal"),
                        WorkerRpaShopInventory(device_id=device_id, installation_id=uuid4(),
                                               available=True, last_discovered_at=now, shops=[]),
                    ])
                    session.flush()
                inventory = session.get(WorkerRpaShopInventory, device_id)
                inventory.shops = [
                    {"localShopId": "a-shared", "platformShopId": "shared", "shopName": "shared",
                     "platform": "douyin", "sessionStored": True},
                    {"localShopId": "z-unique", "platformShopId": f"unique-{index}", "shopName": "unique",
                     "platform": "douyin", "sessionStored": True},
                ]
            session.commit()

            grant = auth.grant.model_copy(update={"device_ids": tuple(devices),
                "all_mapped_shops": tuple(devices), "device_shops": ()})
            authorized = StubAuthorizer(grant)
            principal = ApplicationPrincipal(grant, "synthetic-token")
            service = WorkerPrecheckService(session, authorized)
            assigned = [service.submit(principal, submission(product=f"fairness-{i}")) for i in range(5)]
            assert len({task.target_device_id for task in assigned}) == 5
            assert len({task.input_json["platform_shop_id"] for task in assigned}) == 5

            # With just one mapped platform shop there is no artificial global
            # lock: all five devices may still take work as capacity allows.
            for device_id in devices:
                inventory = session.get(WorkerRpaShopInventory, device_id)
                inventory.shops = [inventory.shops[0]]
            session.commit()
            more = [service.submit(principal, submission(product=f"fairness-single-{i}")) for i in range(5)]
            assert len({task.target_device_id for task in more}) == 5
            assert {task.input_json["platform_shop_id"] for task in more} == {"shared"}
    finally:
        with Session(engine) as session:
            records = select(ApplicationWorkerPrecheck.task_id).where(
                ApplicationWorkerPrecheck.client_id == "pdc-test",
                ApplicationWorkerPrecheck.product_id.like("fairness-%"))
            task_ids = list(session.scalars(records))
            session.execute(delete(ApplicationWorkerPrecheck).where(
                ApplicationWorkerPrecheck.client_id == "pdc-test",
                ApplicationWorkerPrecheck.product_id.like("fairness-%")))
            session.execute(delete(Task).where(Task.task_id.in_(task_ids)))
            session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id.in_(extra_devices)))
            session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id.in_(extra_devices)))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id.in_(extra_devices)))
            session.execute(delete(Device).where(Device.device_id.in_(extra_devices)))
            session.commit()


def test_expired_snapshot_is_skipped_and_new_rpa_snapshot_restores_shop(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    grant = auth.grant.model_copy(update={"all_mapped_shops": (device_id,), "device_shops": ()})
    auth, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        first = {**inventory.shops[0], "sessionRevision": "a" * 64}
        second = {**first, "localShopId": "local-2", "platformShopId": "456", "sessionRevision": "b" * 64}
        inventory.shops = [first, second]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        expired = service.submit(principal, submission(product="retry-product").model_copy(update={"delivery": "product"}))
        assert expired.input_json["local_shop_id"] == "local-1"
        expired.status = "running"
        session.commit()
        context = product_delivery_context(session, auth, device_id, expired.task_id, protocol_v2=True)
        assert context["session_retry_supported"] is True and not context["superseded"]
        ack = PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="c" * 64,
                                              error_code="SHOP_SESSION_EXPIRED")
        acknowledge_product_delivery(session, device_id, expired.task_id, ack)
        replacement = service.submit(principal, submission(product="retry-product").model_copy(update={"delivery": "product"}))
        assert replacement.task_id != expired.task_id
        assert replacement.input_json["local_shop_id"] == "local-2"
        replay = product_delivery_context(session, auth, device_id, expired.task_id, protocol_v2=True)
        assert replay["superseded"] is True and replay["receipt_sha256"] == "c" * 64
        assert acknowledge_product_delivery(session, device_id, expired.task_id, ack).status == "failed"
        with pytest.raises(PrecheckNotFound):
            product_delivery_context(session, auth, device_id, expired.task_id)

        # A transient lack of revision metadata must not reactivate the old
        # snapshot. A genuinely new saved snapshot is eligible again.
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**first, "sessionRevision": None}, second]
        replacement.status = "success"
        replacement.finished_at = datetime.now(UTC)
        session.commit()
        assert service.submit(principal, submission(product="without-revision")).input_json["local_shop_id"] == "local-2"
        inventory.shops = [{**first, "sessionRevision": "d" * 64}, second]
        session.commit()
        assert service.submit(principal, submission(product="refreshed")).input_json["local_shop_id"] == "local-1"


def test_generic_failure_does_not_quarantine_or_redispatch(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**inventory.shops[0], "sessionRevision": "a" * 64}]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        request = submission(product="network-failure").model_copy(update={"delivery": "product"})
        task = service.submit(principal, request)
        task.status = "running"
        session.commit()
        acknowledge_product_delivery(session, device_id, task.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="f" * 64,
                                           error_code="PLATFORM_REQUEST_FAILED"))
        assert service.submit(principal, request).task_id == task.task_id
        assert service.submit(principal, submission(product="next-product")).target_device_id == device_id


def _platform_retry_body(task, *, code=10004, stage="platform", safe_code="PLATFORM_BUSINESS_REJECTED"):
    identity = task.input_json
    return json.dumps({"status": "failed", "error_code": safe_code, "error_message": "设备预检未完成",
        "result": {"kind": "douyin.category_schema", "category_id": identity["category_id"],
                   "device_id": str(task.target_device_id), "local_shop_id": identity["local_shop_id"],
                   "platform_shop_id": identity["platform_shop_id"], "http_status": 200,
                   "platform_code": code, "error_stage": stage, "safe_error_code": safe_code}},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _with_retry(request, task, body):
    return request.model_copy(update={"retry": PrecheckPlatformRetry(previous_task_id=task.task_id, terminal_json=body)})


def _ack_platform_failure(session, task, body):
    task.status = "running"
    session.commit()
    return acknowledge_product_delivery(session, task.target_device_id, task.task_id,
        PrecheckDeliveryAcknowledgement(status="failed", payload_sha256=hashlib.sha256(body.encode()).hexdigest(),
                                        error_code="PLATFORM_BUSINESS_REJECTED"))


def _three_authorized_shops(session, auth, device_id):
    inventory = session.get(WorkerRpaShopInventory, device_id)
    first = {**inventory.shops[0], "sessionRevision": "a" * 64}
    inventory.shops = [first, {**first, "localShopId": "local-2", "platformShopId": "456"},
                       {**first, "localShopId": "local-3", "platformShopId": "789"}]
    session.commit()
    grant = auth.grant.model_copy(update={"all_mapped_shops": (device_id,), "device_shops": ()})
    return StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")


def test_platform_retry_waits_for_ack_then_limits_distinct_shops_and_replays(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    with Session(engine) as session:
        auth, principal = _three_authorized_shops(session, auth, device_id)
        service = WorkerPrecheckService(session, auth)
        request = submission(product="platform-retry").model_copy(update={"delivery": "product"})
        first = service.submit(principal, request)
        body = _platform_retry_body(first)
        retry_first = _with_retry(request, first, body)
        first.status = "running"
        session.commit()
        assert service.submit(principal, retry_first).task_id == first.task_id
        _ack_platform_failure(session, first, body)
        # Ordinary idempotent resubmission never interprets a generic error as an expiry.
        assert service.submit(principal, request).task_id == first.task_id
        second = service.submit(principal, retry_first)
        assert second.input_json["platform_shop_id"] != first.input_json["platform_shop_id"]
        assert service.submit(principal, retry_first).task_id == second.task_id
        # Replaying a genuine old receipt must still recheck that particular
        # old shop's grant, even when the current shop remains authorized.
        limited = auth.grant.model_copy(update={"all_mapped_shops": (), "device_shops": (
            DeviceShopGrant(device_id=device_id, local_shop_id=second.input_json["local_shop_id"],
                            platform_shop_id=second.input_json["platform_shop_id"]),)})
        with pytest.raises(PrecheckNotFound):
            WorkerPrecheckService(session, StubAuthorizer(limited)).submit(
                ApplicationPrincipal(limited, "synthetic-token"), retry_first)
        session.rollback()
        replay = product_delivery_context(session, auth, device_id, first.task_id,
                                          protocol_v2=True, protocol_v3=True, protocol_v4=True)
        assert replay["superseded"] and replay["receipt_sha256"] == hashlib.sha256(body.encode()).hexdigest()
        assert replay["platform_retry_supported"] is False
        with pytest.raises(PrecheckNotFound):
            product_delivery_context(session, auth, device_id, first.task_id, protocol_v2=True, protocol_v3=True)
        body2 = _platform_retry_body(second, code="10004")
        _ack_platform_failure(session, second, body2)
        third = service.submit(principal, _with_retry(request, second, body2))
        assert len({first.input_json["platform_shop_id"], second.input_json["platform_shop_id"],
                    third.input_json["platform_shop_id"]}) == 3
        body3 = _platform_retry_body(third)
        _ack_platform_failure(session, third, body3)
        with pytest.raises(PrecheckPlatformRetryExhausted):
            service.submit(principal, _with_retry(request, third, body3))
        session.rollback()
        assert not session_snapshot_expired(session, first)
        assert service.submit(principal, submission(product="unrelated-product")).task_id


def test_platform_retry_rejects_forgery_other_errors_and_explicit_shop(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    with Session(engine) as session:
        auth, principal = _three_authorized_shops(session, auth, device_id)
        service = WorkerPrecheckService(session, auth)
        request = submission(product="platform-proof").model_copy(update={"delivery": "product"})
        first = service.submit(principal, request)
        body = _platform_retry_body(first)
        _ack_platform_failure(session, first, body)
        for bad in (body + " ", _platform_retry_body(first, code=10008),
                    _platform_retry_body(first, stage="session"),
                    _platform_retry_body(first, safe_code="PLATFORM_REQUEST_FAILED"),
                    body.replace('"category_id":"1000005146"', '"category_id":"999"')):
            with pytest.raises(PrecheckInvalidResult):
                service.submit(principal, _with_retry(request, first, bad))
            session.rollback()
        with pytest.raises(PrecheckNotFound):
            service.submit(principal, _with_retry(submission(product="another").model_copy(
                update={"delivery": "product"}), first, body))
        session.rollback()
        selected = submission(product="explicit-shop").model_copy(update={"delivery": "product"})
        selected = selected.model_copy(update={"input": selected.input.model_copy(update={"shop_id": mapped_shop_id("123")})})
        pinned = service.submit(principal, selected)
        pinned_body = _platform_retry_body(pinned)
        _ack_platform_failure(session, pinned, pinned_body)
        with pytest.raises(PrecheckPlatformRetryExhausted):
            service.submit(principal, _with_retry(selected, pinned, pinned_body))
        session.rollback()


def test_platform_retry_without_another_shop_preserves_failure(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        service = WorkerPrecheckService(session, auth)
        request = submission(product="platform-no-alternative").model_copy(update={"delivery": "product"})
        first = service.submit(principal, request)
        body = _platform_retry_body(first)
        _ack_platform_failure(session, first, body)
        with pytest.raises(PrecheckPlatformRetryExhausted):
            service.submit(principal, _with_retry(request, first, body))
        session.rollback()
        assert session.get(Task, first.task_id).error_code == "PLATFORM_BUSINESS_REJECTED"
        assert service.submit(principal, request).task_id == first.task_id


def test_platform_retry_counts_the_same_shop_once_across_devices(ready_precheck):
    engine, _, auth, first_device = ready_precheck
    second_device, now = uuid4(), datetime.now(UTC)
    try:
        with Session(engine) as session:
            inventory = session.get(WorkerRpaShopInventory, first_device)
            inventory.shops = [{**inventory.shops[0], "sessionRevision": "a" * 64}]
            grant = auth.grant.model_copy(update={"all_mapped_shops": (first_device,), "device_shops": ()})
            authorized, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
            session.commit()
            request = submission(product="platform-multidevice").model_copy(update={"delivery": "product"})
            first = WorkerPrecheckService(session, authorized).submit(principal, request)
            body = _platform_retry_body(first)
            _ack_platform_failure(session, first, body)
            session.add(Device(device_id=second_device, team_id=session.get(Device, first_device).team_id,
                               display_name="second worker", enabled=True))
            session.flush()
            duplicate = {"localShopId": "duplicate", "platformShopId": "123", "shopName": "same shop",
                         "platform": "douyin", "sessionStored": True, "sessionRevision": "b" * 64}
            session.add_all([
                DeviceRuntime(device_id=second_device, worker_version="0.5.2", started_at=now,
                              last_seen_at=now, connection_status="online"),
                DeviceSkillCapability(device_id=second_device, skill_id="douyin.category_schema",
                                      display_name="test", runtime="python", skill_version="1", classification="internal"),
                WorkerRpaShopInventory(device_id=second_device, installation_id=uuid4(), available=True,
                    last_discovered_at=now, shops=[duplicate, {**duplicate, "localShopId": "other", "platformShopId": "456"}]),
            ])
            session.commit()
            grant = grant.model_copy(update={"device_ids": (first_device, second_device),
                                            "all_mapped_shops": (first_device, second_device)})
            authorized, principal = StubAuthorizer(grant), ApplicationPrincipal(grant, "synthetic-token")
            replacement = WorkerPrecheckService(session, authorized).submit(principal, _with_retry(request, first, body))
            assert replacement.target_device_id == second_device
            assert replacement.input_json["platform_shop_id"] == "456"
    finally:
        with Session(engine) as session:
            ids = list(session.scalars(select(Task.task_id).where(
                Task.created_by_user_id == auth.grant.authorized_by_user_id, Task.skill_id == "douyin.category_schema")))
            session.execute(delete(ApplicationWorkerPrecheck).where(ApplicationWorkerPrecheck.client_id == "pdc-test"))
            session.execute(delete(Task).where(Task.task_id.in_(ids)))
            session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id == second_device))
            session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id == second_device))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id == second_device))
            session.execute(delete(Device).where(Device.device_id == second_device))
            session.commit()


def test_platform_retry_mixed_expiry_chain_stops_after_three_shops(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    with Session(engine) as session:
        auth, principal = _three_authorized_shops(session, auth, device_id)
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [*inventory.shops, {**inventory.shops[0], "localShopId": "local-4", "platformShopId": "000"}]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        request = submission(product="platform-mixed-expiry").model_copy(update={"delivery": "product"})
        first = service.submit(principal, request)
        body = _platform_retry_body(first)
        _ack_platform_failure(session, first, body)
        second = service.submit(principal, _with_retry(request, first, body))
        second.status = "running"
        session.commit()
        acknowledge_product_delivery(session, device_id, second.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="a" * 64, error_code="SHOP_SESSION_EXPIRED"))
        third = service.submit(principal, request)
        assert len({first.input_json["platform_shop_id"], second.input_json["platform_shop_id"],
                    third.input_json["platform_shop_id"]}) == 3
        third.status = "running"
        session.commit()
        acknowledge_product_delivery(session, device_id, third.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="b" * 64, error_code="SHOP_SESSION_EXPIRED"))
        with pytest.raises(PrecheckPlatformRetryExhausted):
            service.submit(principal, request)
        session.rollback()


def test_platform_retry_concurrent_replay_creates_only_one_replacement(ready_precheck):
    engine, _, auth, device_id = ready_precheck
    with Session(engine) as session:
        auth, principal = _three_authorized_shops(session, auth, device_id)
        service = WorkerPrecheckService(session, auth)
        request = submission(product="platform-concurrent").model_copy(update={"delivery": "product"})
        first = service.submit(principal, request)
        body = _platform_retry_body(first)
        _ack_platform_failure(session, first, body)
        retry = _with_retry(request, first, body)
        first_id = first.task_id
    barrier = Barrier(4)
    def submit_once(_):
        with Session(engine) as session:
            barrier.wait(timeout=10)
            return WorkerPrecheckService(session, auth).submit(principal, retry).task_id
    with ThreadPoolExecutor(max_workers=4) as pool:
        assigned = list(pool.map(submit_once, range(4)))
    assert len(set(assigned)) == 1 and assigned[0] != first_id
    with Session(engine) as session:
        context = Task.input_json["_precheck_context"]
        tasks = session.scalars(select(Task.task_id).where(
            context["client_id"].astext == principal.grant.client_id,
            context["product_id"].astext == "platform-concurrent")).all()
        assert len(tasks) == 2


def test_worker_observed_expiry_is_snapshot_bound_and_can_recover(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        install = inventory.installation_id
        shop = {**inventory.shops[0], "sessionRevision": "a" * 64}
        inventory.shops = [shop]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        queued = service.submit(principal, submission(product="health-before"))
        checked = datetime.now(UTC)
        report = lambda item: RpaInventoryReport.model_validate({
            "available": True, "installation_id": install, "shops": [item],
        })
        save_rpa_inventory(session, device_id, report({
            **shop, "sessionStatus": "invalid", "sessionCheckedAt": checked.isoformat(),
        }))
        assert session_snapshot_expired(session, queued)
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, submission(product="health-expired"))
        session.rollback()

        # A network error/restart reporting no new result does not make a
        # confirmed expired snapshot usable again.
        save_rpa_inventory(session, device_id, report(shop))
        assert session.get(WorkerRpaShopInventory, device_id).shops[0]["sessionStatus"] == "invalid"
        assert session_snapshot_expired(session, queued)

        save_rpa_inventory(session, device_id, report({
            **shop, "sessionStatus": "valid", "sessionCheckedAt": (checked + timedelta(seconds=1)).isoformat(),
        }))
        assert not session_snapshot_expired(session, queued)

        # A newly saved Session is a different snapshot, not the old failure.
        save_rpa_inventory(session, device_id, report({**shop, "sessionRevision": "b" * 64}))
        assert session.get(WorkerRpaShopInventory, device_id).shops[0]["sessionStatus"] is None
        assert service.submit(principal, submission(product="health-refreshed")).target_device_id == device_id


def test_compass_observation_is_preserved_only_for_the_same_snapshot(ready_precheck):
    engine, _, _, device_id = ready_precheck
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        install = inventory.installation_id
        shop = {**inventory.shops[0], "sessionRevision": "a" * 64}
        checked = datetime.now(UTC)
        def report(item):
            return RpaInventoryReport.model_validate({
                "available": True, "installation_id": install, "shops": [item],
            })
        save_rpa_inventory(session, device_id, report({**shop, "compassSessionStatus": "invalid",
                                                      "compassSessionCheckedAt": checked.isoformat()}))
        save_rpa_inventory(session, device_id, report(shop))
        assert session.get(WorkerRpaShopInventory, device_id).shops[0]["compassSessionStatus"] == "invalid"
        save_rpa_inventory(session, device_id, report({**shop, "compassSessionStatus": "valid",
            "compassSessionCheckedAt": (checked + timedelta(seconds=1)).isoformat()}))
        assert session.get(WorkerRpaShopInventory, device_id).shops[0]["compassSessionStatus"] == "valid"
        save_rpa_inventory(session, device_id, report({**shop, "sessionRevision": "b" * 64}))
        assert session.get(WorkerRpaShopInventory, device_id).shops[0]["compassSessionStatus"] is None


def test_network_failure_does_not_clear_an_earlier_confirmed_expiry(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**inventory.shops[0], "sessionRevision": "a" * 64}]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        first, second, queued = [service.submit(principal, submission(product=name).model_copy(
            update={"delivery": "product"})) for name in ("expired-first", "network-next", "queued-last")]
        first.status = second.status = "running"
        session.commit()
        acknowledge_product_delivery(session, device_id, first.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="a" * 64,
                                           error_code="SHOP_SESSION_EXPIRED"))
        acknowledge_product_delivery(session, device_id, second.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="b" * 64,
                                           error_code="PLATFORM_REQUEST_FAILED"))
        assert session_snapshot_expired(session, queued)
        # The general merchant identity endpoint cannot prove the more
        # specific category precheck login has recovered on the same snapshot.
        inventory = session.get(WorkerRpaShopInventory, device_id)
        checked = datetime.now(UTC) + timedelta(seconds=1)
        save_rpa_inventory(session, device_id, RpaInventoryReport.model_validate({
            "available": True, "installation_id": inventory.installation_id,
            "shops": [{**inventory.shops[0], "sessionStatus": "valid", "sessionCheckedAt": checked.isoformat()}],
        }))
        assert session_snapshot_expired(session, queued)
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, submission(product="still-expired"))


def test_retry_chooses_another_shop_even_when_same_shop_exists_on_another_device(ready_precheck):
    engine, _, auth, first_device = ready_precheck
    second_device = uuid4()
    now = datetime.now(UTC)
    request = submission(product="same-shop-on-two-devices").model_copy(update={"delivery": "product"})
    try:
        with Session(engine) as session:
            inventory = session.get(WorkerRpaShopInventory, first_device)
            inventory.shops = [{**inventory.shops[0], "sessionRevision": "a" * 64}]
            grant = auth.grant.model_copy(update={"all_mapped_shops": (first_device,), "device_shops": ()})
            authorized = StubAuthorizer(grant)
            principal = ApplicationPrincipal(grant, "synthetic-token")
            session.commit()
            first = WorkerPrecheckService(session, authorized).submit(principal, request)
            first.status = "running"
            session.commit()
            acknowledge_product_delivery(session, first_device, first.task_id,
                PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="d" * 64,
                                               error_code="SHOP_SESSION_EXPIRED"))
            session.add(Device(device_id=second_device, team_id=session.get(Device, first_device).team_id,
                               display_name="second worker", enabled=True))
            session.flush()
            duplicate_shop = {"localShopId": "duplicate", "platformShopId": "123", "shopName": "same shop",
                              "platform": "douyin", "sessionStored": True, "sessionRevision": "b" * 64}
            session.add_all([
                DeviceRuntime(device_id=second_device, worker_version="0.5.2", started_at=now,
                              last_seen_at=now, connection_status="online"),
                DeviceSkillCapability(device_id=second_device, skill_id="douyin.category_schema",
                                      display_name="test", runtime="python", skill_version="1", classification="internal"),
                WorkerRpaShopInventory(device_id=second_device, installation_id=uuid4(), available=True,
                                       last_discovered_at=now, shops=[duplicate_shop]),
            ])
            session.commit()
            grant = grant.model_copy(update={"device_ids": (first_device, second_device),
                                            "all_mapped_shops": (first_device, second_device)})
            authorized = StubAuthorizer(grant)
            principal = ApplicationPrincipal(grant, "synthetic-token")
            service = WorkerPrecheckService(session, authorized)
            with pytest.raises(PrecheckUnavailable):
                service.submit(principal, request)
            session.rollback()
            inventory = session.get(WorkerRpaShopInventory, second_device)
            inventory.shops = [duplicate_shop, {**duplicate_shop, "localShopId": "other",
                                                  "platformShopId": "456", "sessionRevision": "c" * 64}]
            session.commit()
            replacement = service.submit(principal, request)
            assert replacement.target_device_id == second_device
            assert replacement.input_json["platform_shop_id"] == "456"
    finally:
        with Session(engine) as session:
            task_ids = list(session.scalars(select(Task.task_id).where(
                Task.created_by_user_id == auth.grant.authorized_by_user_id, Task.skill_id == "douyin.category_schema")))
            session.execute(delete(ApplicationWorkerPrecheck).where(ApplicationWorkerPrecheck.client_id == "pdc-test"))
            session.execute(delete(Task).where(Task.task_id.in_(task_ids)))
            session.execute(delete(WorkerRpaShopInventory).where(WorkerRpaShopInventory.device_id == second_device))
            session.execute(delete(DeviceSkillCapability).where(DeviceSkillCapability.device_id == second_device))
            session.execute(delete(DeviceRuntime).where(DeviceRuntime.device_id == second_device))
            session.execute(delete(Device).where(Device.device_id == second_device))
            session.commit()


def test_expired_only_shop_waits_until_rpa_saves_a_new_snapshot(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**inventory.shops[0], "sessionRevision": "a" * 64}]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        request = submission(product="wait-for-session").model_copy(update={"delivery": "product"})
        task = service.submit(principal, request)
        queued = service.submit(principal, submission(product="already-queued").model_copy(update={"delivery": "product"}))
        task.status = "running"
        session.commit()
        acknowledge_product_delivery(session, device_id, task.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="e" * 64,
                                           error_code="SHOP_SESSION_EXPIRED"))
        assert session_snapshot_expired(session, queued)
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, request)
        session.rollback()
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**inventory.shops[0], "sessionRevision": "b" * 64}]
        session.commit()
        replacement = service.submit(principal, request)
        assert replacement.task_id != task.task_id and replacement.target_device_id == device_id


def test_late_success_does_not_reenable_an_expired_session_snapshot(ready_precheck):
    engine, principal, auth, device_id = ready_precheck
    with Session(engine) as session:
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**inventory.shops[0], "sessionRevision": "a" * 64}]
        session.commit()
        service = WorkerPrecheckService(session, auth)
        first = service.submit(principal, submission(product="first").model_copy(update={"delivery": "product"}))
        late = service.submit(principal, submission(product="late").model_copy(update={"delivery": "product"}))
        queued = service.submit(principal, submission(product="queued").model_copy(update={"delivery": "product"}))
        first.status = late.status = "running"
        session.commit()
        acknowledge_product_delivery(session, device_id, first.task_id,
            PrecheckDeliveryAcknowledgement(status="failed", payload_sha256="a" * 64, error_code="SHOP_SESSION_EXPIRED"))
        acknowledge_product_delivery(session, device_id, late.task_id,
            PrecheckDeliveryAcknowledgement(status="success", payload_sha256="b" * 64))
        assert session_snapshot_expired(session, queued)
        from unittest.mock import Mock
        from app.modules.devices.service import DeviceService
        repository = Mock()
        repository.get_for_actor.return_value = object()
        view = DeviceService(session, repository=repository).get_local_shops(Mock(), device_id)
        assert view.shops[0].session_status == "invalid"
        with pytest.raises(PrecheckUnavailable):
            service.submit(principal, submission(product="new-after-expiry"))
        session.rollback()
        inventory = session.get(WorkerRpaShopInventory, device_id)
        inventory.shops = [{**inventory.shops[0], "sessionRevision": "b" * 64}]
        session.commit()
        view = DeviceService(session, repository=repository).get_local_shops(Mock(), device_id)
        assert view.shops[0].session_status == "unknown"
        assert service.submit(principal, submission(product="new-after-refresh")).target_device_id == device_id


def test_application_precheck_does_not_expose_legacy_session_routes(ready_precheck, tmp_path):
    import hashlib
    import json

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
    from app.core.config import Settings, get_settings
    from app.core.database import get_database_session
    from app.core.exceptions import install_exception_handlers
    from app.core.security import SecretCipher, get_secret_cipher
    from app.modules.workers.precheck_api import application_router

    engine, principal, _, device_id = ready_precheck
    token = "synthetic_application_token_1234567890"
    grant = principal.grant.model_dump(mode="json")
    grant["token_sha256"] = hashlib.sha256(token.encode()).hexdigest()
    path = tmp_path / "application-grants.json"
    path.write_text(json.dumps({"version": 1, "clients": [grant]}), encoding="utf-8")
    application = FastAPI()
    install_exception_handlers(application)
    application.include_router(application_router)
    state = {"settings": Settings(application_worker_precheck_enabled=True,
                                   application_worker_precheck_clients_file=path,
                                   )}
    application.dependency_overrides[get_settings] = lambda: state["settings"]
    application.dependency_overrides[get_secret_cipher] = lambda: SecretCipher(Fernet.generate_key().decode())

    def database():
        with Session(engine) as session:
            yield session
    application.dependency_overrides[get_database_session] = database
    headers = {"Authorization": f"Bearer {token}", "X-Application-ID": grant["client_id"]}
    with TestClient(application, base_url="https://integration.test") as client:
        assert client.post("/internal/applications/v1/worker-prechecks", json=submission().model_dump(), headers=headers).status_code == 202
        assert client.get("/internal/applications/v1/shops", headers=headers).status_code == 404
        state["settings"] = Settings(application_worker_precheck_enabled=False,
            application_shop_session_clients_file=path)
        assert client.post("/internal/applications/v1/worker-prechecks", json=submission().model_dump(), headers=headers).status_code == 503
        assert client.get("/internal/applications/v1/shops", headers=headers).status_code == 404
        assert client.get(f"/internal/applications/v1/shops/{uuid4()}/session", headers=headers).status_code == 404


def test_migration_refuses_to_drop_nonempty_feature_records(ready_precheck, monkeypatch):
    import importlib
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text

    engine, _, _, device_id = ready_precheck
    with engine.connect() as connection:
        database_name = connection.exec_driver_sql("SELECT current_database()").scalar_one()
        if database_name not in {"control_center_feat_worker_capability_precheck", "control_center_feat_windows_execution_slim"}:
            pytest.skip("The 0050 downgrade guard is exercised only on an isolated Feature database")
        initial_head = connection.scalar(text("SELECT version_num FROM alembic_version"))
    # Exercise the existing 0050 guard directly. Newer migrations must not be
    # downgraded merely to reach it, since they may contain unrelated data.
    with engine.connect() as connection:
        migration = importlib.import_module("migrations.versions.20261110_0050_worker_rpa_precheck_v1")
        monkeypatch.setattr(migration, "FEATURE_DATABASE", database_name)
        with Operations.context(MigrationContext.configure(connection)):
            with pytest.raises(RuntimeError, match="retain schema and audit data"):
                migration.downgrade()
        connection.rollback()
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == initial_head
        assert connection.scalar(select(WorkerRpaShopInventory.device_id).where(
            WorkerRpaShopInventory.device_id == device_id)) == device_id


@pytest.mark.parametrize("pure", [False, True])
@pytest.mark.parametrize(("delivery_mode", "operation"), [
    ("central", "schema"), ("product", "schema"), ("product", "tree"),
    ("product", "search"), ("product", "predict"),
])
def test_synthetic_http_chain_uses_signed_capability_and_real_postgres(ready_precheck, tmp_path, monkeypatch, delivery_mode, operation, pure):
    import asyncio
    import base64
    import hashlib
    import io
    import json
    from pathlib import Path
    import zipfile

    import app
    import httpx
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi import FastAPI
    from app.core.config import Settings, get_settings
    from app.core.database import get_database_session
    from app.core.exceptions import install_exception_handlers
    from app.core.security import SecretCipher, get_secret_cipher
    from app.modules.tasks.worker_api import router as task_router
    from app.modules.workers import precheck_api
    from app.modules.workers.api import router as worker_router
    from app.modules.workers.auth import get_worker_principal
    from app.modules.workers.capability_package_api import build_capability_package_router
    from app.modules.workers.service import WorkerPrincipal

    # Both packages deliberately use the project's `app` name; for this
    # in-process synthetic test add only the local Worker source path.
    worker_root = Path(__file__).resolve().parents[3] / "worker"
    app.__path__.append(str(worker_root / "app"))
    import app.shared
    app.shared.__path__.append(str(worker_root / "app/shared"))
    from app.capability_host import CapabilityHost
    from app.capability_runtime import CapabilityRuntime
    from app.capability_updates import CapabilityUpdater
    from app.client import WorkerApiClient
    from app.config import WorkerSettings
    from app.rpa_session_bridge import LocalSession
    from app.worker import Worker

    engine, principal, auth, device_id = ready_precheck
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    code = (worker_root / "capabilities/douyin_category_schema/capability.py").read_bytes()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("capability.py", code)
    blob = buffer.getvalue()
    digest = hashlib.sha256(blob).hexdigest()
    manifest = json.dumps({"schema_version": 1, "sequence": 1, "packages": [{
        "skill_id": "douyin.category_schema", "version": "2.0.0", "entrypoint": "capability.py",
        "host_api_version": 1, "sha256": digest, "size": len(blob)}]}, separators=(",", ":")).encode()
    artifacts = tmp_path / "server-artifacts"
    (artifacts / "packages").mkdir(parents=True)
    (artifacts / "manifest.json").write_bytes(manifest)
    (artifacts / "manifest.sig").write_bytes(private.sign(manifest))
    (artifacts / "packages" / f"{digest}.zip").write_bytes(blob)
    application = FastAPI()
    install_exception_handlers(application)
    application.include_router(precheck_api.application_router)
    application.include_router(precheck_api.worker_router)
    application.include_router(task_router)
    application.include_router(worker_router)
    application.include_router(build_capability_package_router(artifacts))
    settings = Settings(application_worker_precheck_enabled=True, worker_precheck_pure_signer_enabled=pure)
    application.dependency_overrides[get_settings] = lambda: settings
    application.dependency_overrides[precheck_api.require_precheck_application] = lambda: principal
    application.dependency_overrides[precheck_api._precheck_authenticator] = lambda: auth
    application.dependency_overrides[get_worker_principal] = lambda: WorkerPrincipal(device_id=device_id)
    application.dependency_overrides[get_secret_cipher] = lambda: SecretCipher(Fernet.generate_key().decode())

    def database():
        with Session(engine) as session:
            yield session
    application.dependency_overrides[get_database_session] = database

    class SyntheticSigner:
        def __init__(self, **kwargs):
            pass

        def sign(self, request):
            assert request.cookie.get_secret_value() == "session=synthetic-cookie"
            return DouyinSignResult(ok=True, a_bogus="synthetic-signature", duration_ms=1)
    monkeypatch.setattr(precheck_api, "DouyinSignerClient", SyntheticSigner)
    platform_calls = []
    product_calls = []
    central_clients = []
    signed_inputs = []
    if pure:
        from app.integrations.douyin_signer import pure_algorithm
        generate = pure_algorithm.generate

        def record_pure_input(query, user_agent, **kwargs):
            signed_inputs.append((query, user_agent, kwargs["body"]))
            return generate(query, user_agent, **kwargs)

        monkeypatch.setattr(pure_algorithm, "generate", record_pure_input)

    def platform(request):
        platform_calls.append(request.url.path)
        assert request.headers["cookie"] == "session=synthetic-cookie"
        assert request.url.params.get("a_bogus")
        if pure:
            unsigned_url = str(request.url.copy_remove_param("a_bogus"))
            assert signed_inputs == [(unsigned_url.split("?", 1)[1], request.headers["user-agent"], request.content)]
        if operation == "schema":
            data = {"model": {"category_properties": {"items": [
                {"id": "large", "options": [{"id": index, "name": "选项" * 8} for index in range(2500)]}]}}}
        elif operation == "tree":
            data = [{"id": 1, "name": "家居", "parent_cid": 0, "is_leaf": False}]
        elif operation == "search":
            data = [{"id": 1, "name": "家居"}]
        else:
            data = {"predict_cid": 1, "candidate_category_details": [{"first_cid": 1, "first_cname": "家居"}]}
        return httpx.Response(200, json={"code": "0", "data": data})

    async def product(request):
        product_calls.append(request.url.path)
        payload = json.loads(request.content)
        if operation == "schema":
            assert payload["result"]["items"][0]["options"][-1]["id"] == 2499
        else:
            assert payload["result"]["operation"] == operation and "data" in payload["result"]
        task_id = request.url.path.rsplit("/", 1)[-1]
        context = await central_clients[0].get(f"/api/v1/worker/tasks/{task_id}/precheck-delivery-context",
                                               headers={"X-Precheck-Protocol": "3"})
        assert context.status_code == 200 and context.json()["client_id"] == principal.grant.client_id
        assert context.json()["product_id"] == "product-a" and "result" not in context.json()
        assert context.json()["operation"] == operation
        return httpx.Response(200, json={"task_id": task_id, "accepted": True})

    class FakeRpa:
        async def read_session(self, local_shop_id, platform_shop_id):
            assert (local_shop_id, platform_shop_id) == ("local-1", "123")
            return LocalSession(localShopId=local_shop_id, platformShopId=platform_shop_id, platform="douyin",
                userAgent="synthetic-agent", cookies=[{"name": "session", "value": "synthetic-cookie",
                                                       "domain": ".jinritemai.com", "path": "/"}])

    class NoopExecutor:
        def can_claim(self):
            return True

        async def execute(self, task):
            raise AssertionError("signed capability should handle the task")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="https://integration.test") as http, \
                   httpx.AsyncClient(transport=httpx.MockTransport(product), base_url="https://product.test") as product_http:
            central_clients.append(http)
            worker_settings = WorkerSettings(server_url="https://integration.test", device_id=device_id,
                                             device_token="synthetic-device-token", runtime_root=tmp_path / "runtime")
            client = WorkerApiClient(worker_settings, client=http, product_client=product_http)
            updater = CapabilityUpdater((tmp_path / "installed-capabilities").resolve(), public, 1)
            runtime = CapabilityRuntime(updater, CapabilityHost(device_id, client, FakeRpa(), transport=httpx.MockTransport(platform)))
            worker = Worker(worker_settings, client, NoopExecutor(), capability_runtime=runtime)
            await worker._refresh_capabilities_if_due()
            assert runtime.descriptors()[0].skill_id == "douyin.category_schema"
            await worker._heartbeat_once()
            request = submission().model_copy(update={"delivery": delivery_mode})
            if operation != "schema":
                inputs = {"category_id": "0", "title": "fixture", "operation": operation}
                if operation == "predict":
                    inputs["image_url"] = "https://image.test/a.jpg"
                request = PrecheckSubmission.model_validate({"kind": "douyin.category_schema", "delivery": delivery_mode,
                    "context": {"product_id": "product-a", "revision": 1, "attempt": 1}, "input": inputs})
            created = await http.post("/internal/applications/v1/worker-prechecks", json=request.model_dump())
            assert created.status_code == 202
            task = await client.claim()
            assert task is not None and str(task.task_id) == created.json()["task_id"]
            assert task.result_delivery == delivery_mode and "_result_delivery" not in task.input
            await worker._execute_task(task)
            status = await http.get(f"/internal/applications/v1/worker-prechecks/{task.task_id}")
            assert status.status_code == 200
            result = status.json()
            assert result["status"] == "success"
            if delivery_mode == "central":
                assert result["result"]["platform_code"] == 0
                assert result["result"]["items"][0]["options"][-1]["id"] == 2499
                assert len(status.content) > 64 * 1024 and product_calls == []
            else:
                assert set(result["result"]) == {"delivery_sha256"}
                assert product_calls == [f"/api/v1/worker-precheck-results/{task.task_id}"]
            assert "synthetic-cookie" not in status.text and "synthetic-signature" not in status.text
            assert worker.result_outbox.pending() == []
            assert platform_calls == [{"schema": "/product/tproduct/getSchema", "tree": "/product/tproduct/categoryOptionsN",
                                       "search": "/product/tproduct/searchCategoryN", "predict": "/product/tproduct/predictCategoryN"}[operation]]
            assert (await client.claim()) is None
    try:
        asyncio.run(exercise())
    finally:
        app.__path__.remove(str(worker_root / "app"))
        app.shared.__path__.remove(str(worker_root / "app/shared"))
