import base64
import hashlib
import json
import time
from uuid import uuid4
from pathlib import Path
from alembic import command
from alembic.config import Config

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.database import get_database_session
from app.modules.access.contracts import ActorContext
from app.modules.access.enums import DataScope
from app.modules.access.models import Team, TeamDeviceAccess
from app.modules.api_tokens.api import require_human_administrator
from app.modules.devices.models import Device
from app.modules.workers.models import WorkerDeviceCredential
from app.modules.workers.service import WorkerService
from app.modules.workers.software_api import build_software_router
from app.modules.workers.watchdog_contract import WatchdogReport
from app.modules.workers.watchdog_service import save_watchdog_report
from app.modules.workers.watchdog_models import DeviceWatchdogStatus, DeviceSoftware

pytestmark = pytest.mark.integration


def test_device_policy_is_opt_in_cas_and_separate_from_heartbeats(postgresql_engine, tmp_path):
    team, first, second = uuid4(), uuid4(), uuid4()
    manager = ActorContext(user_id=uuid4(), user_display_name="admin", team_id=team,
        membership_id=uuid4(), role_code="member", data_scope=DataScope.TEAM)
    application = FastAPI()
    application.include_router(build_software_router(tmp_path))
    def database():
        with Session(postgresql_engine) as session:
            yield session
    application.dependency_overrides[get_database_session] = database
    api = TestClient(application, raise_server_exceptions=False)
    admin = f"/api/v1/devices/{first}/software"
    worker = "/api/v1/worker/software"
    try:
        def auth(key):
            with Session(postgresql_engine) as session:
                token = WorkerService(session).issue_token(key)
                session.commit()
                return {"Authorization": "Bearer " + token, "X-Device-ID": str(key)}
        with Session(postgresql_engine) as session:
            session.add(Team(team_id=team, name=str(team)))
            session.flush()
            for key in (first, second):
                session.add(Device(device_id=key, team_id=team, display_name=str(key)))
                session.flush()
                session.add(TeamDeviceAccess(team_id=team, device_id=key))
            session.commit()
        a, b = auth(first), auth(second)
        assert api.get(admin, headers=a).status_code != 200
        application.dependency_overrides[require_human_administrator] = lambda: manager
        assert api.get(worker, headers=a).json()["policy"]["listing"] == "local"
        values = {"listing":"managed", "revision":0, "restart":True, "auto_update":True}
        assert api.put(admin, json={**values, "path":"other"}).status_code == 422
        assert api.put(admin, json=values).json()["revision"] == 1
        assert api.put(admin, json=values).status_code == 409
        assert api.get(admin).json()["policy"]["revision"] == 1
        folder = tmp_path / "managed" / "listing-tool"
        (folder / "targets").mkdir(parents=True)
        (folder / "packages").mkdir()
        payload = b"test offline archive"
        digest = hashlib.sha256(payload).hexdigest()
        meta = {"product":"listing-tool", "version":"0.3.63", "sha256":digest}
        (folder/"release.json").write_text(json.dumps(meta))
        (folder/"publisher.pub.xml").write_bytes(b"public")
        (folder/"release.sig").write_bytes(b"test")
        (folder/"packages"/(digest+".zip")).write_bytes(payload)
        path = worker + "/listing-tool/" + digest
        assert api.get(path, headers=a).status_code == 404
        def permit(ttl):
            (folder/"targets"/(str(first)+".json")).write_text(json.dumps(
                {"device":str(first), "revision":1, "sha256":digest, "until":time.time()+ttl}))
        permit(-1)
        assert api.get(path, headers=a).status_code == 404
        permit(300)
        offer = api.get(worker, headers=a).json()["releases"]["listing-tool"]
        assert base64.b64decode(offer["release.json"]) == (folder/"release.json").read_bytes()
        assert api.get(path, headers=a).content == payload
        assert api.get(worker, headers=b).json()["releases"] == {}
        assert api.get(path, headers=b).status_code == 404
        assert api.get(path.replace(digest,"a"*64), headers=a).status_code == 404
        assert api.get(worker+"/other/"+digest, headers=a).status_code == 422
        with Session(postgresql_engine) as session:
            assert save_watchdog_report(session, first, WatchdogReport(version="0.1.8", sequence=21, items=[]))
        report = dict(sequence=21, revision=1, guard="0.1.8", guard_state="current",
                      listing="0.3.63", listing_state="busy", listing_running=True)
        assert api.put(worker, headers=a, json={**report, "account":"forbidden"}).status_code == 422
        assert api.put(worker, headers=a, json=report).status_code == 204
        assert api.put(worker, headers=a, json={**report, "sequence":20}).status_code == 409
        assert api.get(admin).json()["observed"] == report
        assert api.put(admin, json={"revision":1, "listing":"off"}).status_code == 200
        assert api.get(path, headers=a).status_code == 404
        assert api.put(worker, headers=a, json=report).status_code == 409
        assert api.get(admin).json()["observed"]["revision"] != api.get(admin).json()["policy"]["revision"]
        # Native channels share the same device, release grant and heartbeat fence.
        clients = {"sourcing": {"mode": "managed", "auto_update": True, "restart": False},
                   "workstation": {"mode": "off"},
                   "douyin-collector": {"mode":"managed", "auto_update":True, "restart":False}}
        assert api.put(admin, json={"revision": 2, "clients":{"douyin-collector":{
            "mode":"managed", "restart":True}}}).status_code == 422
        assert api.put(admin, json={"revision": 2, "clients": {"wrong": {}}}).status_code == 422
        assert api.put(admin, json={"revision": 2, "clients": {"sourcing": {"mode": "off", "restart": True}}}).status_code == 422
        update = {"revision": 2, "clients": clients, "listing": "off"}
        assert api.put(admin, json=update).json()["revision"] == 3
        assert api.put(admin, json=update).status_code == 409
        for kind in ("sourcing", "workstation"):
            native = tmp_path / "managed" / kind
            (native/"targets").mkdir(parents=True)
            (native/"packages").mkdir()
            info = {"schema_version": 1, "sequence": 102, "platform": "windows-x86_64",
                    "version": "0.1.54", "sha256": digest}
            if kind == "workstation":
                info.update(version="0.6.0-dev.123", helper_tree_sha256="e"*64)
            (native/"manifest.json").write_text(json.dumps(info))
            (native/"manifest.sig").write_bytes(b"signature")
            (native/"packages"/(digest+".zip")).write_bytes(payload)
            (native/"targets"/(str(first)+".json")).write_text(json.dumps(
                {"device":str(first), "revision":3, "sha256":digest, "until":time.time()+180}))
        assert api.get(admin).json()["latest"]["workstation"] == "0.6.0-dev.123"
        assert api.get(worker, headers=a).json()["releases"]["sourcing"]["approved"]
        assert api.get(worker+"/sourcing/"+digest, headers=a).content == payload
        assert api.get(worker+"/sourcing/"+digest, headers=b).status_code == 404
        assert api.get(worker+"/workstation/"+digest, headers=a).status_code == 404
        extension = tmp_path / "managed" / "douyin-collector"
        (extension/"targets").mkdir(parents=True)
        (extension/"packages").mkdir()
        (extension/"release.json").write_text(json.dumps({"version":"0.4.6","product":"douyin-collector","sha256":digest}))
        for name in ("release.sig", "publisher.pub.xml"):
            (extension/name).write_bytes(b"test")
        (extension/"packages"/(digest+".zip")).write_bytes(payload)
        url = worker+"/douyin-collector/"+digest
        assert api.get(url, headers=a).status_code == 404
        (extension/"targets"/(str(first)+".json")).write_text(json.dumps(
            {"device":str(first), "revision":3, "sha256":digest, "until":time.time()+180}))
        assert api.get(url, headers=a).content == payload
        assert api.get(url, headers=b).status_code == 404
        with Session(postgresql_engine) as session:
            # The deployed 0.1.8 reader uses extra=forbid on this JSON object.
            assert set(session.get(DeviceSoftware, first).policy) == {"listing","auto_update","restart","guard_update"}
            assert save_watchdog_report(session, first, WatchdogReport(version="0.1.9", sequence=22, items=[]))
        status = {"version":"0.6.0-dev.123", "running":True, "state":"current"}
        fresh = {**report, "revision":3, "sequence":22, "guard":"0.1.9", "clients":{"workstation":status}}
        assert api.put(worker, headers=a, json={**fresh,"clients":{"sourcing":status}}).status_code == 422
        assert api.put(worker, headers=a, json={**fresh,"clients":{"douyin-collector":status}}).status_code == 422
        fresh["clients"]["douyin-collector"] = {**status, "version":"0.4.6"}
        assert api.put(worker, headers=a, json=fresh).status_code == 204
        assert api.get(admin).json()["observed"] == fresh
        assert api.put(worker, headers=a, json=fresh).status_code == 409
        # The legacy UI cannot silently clear either software assignment.
        assert api.put(admin, json={"revision":3, "listing":"off"}).json()["clients"]["sourcing"] == clients["sourcing"]
        assert api.get(admin).json()["policy"]["clients"]["douyin-collector"] == clients["douyin-collector"]
        assert api.get(url, headers=a).status_code == 404
        assert api.get(worker+"/sourcing/"+digest, headers=a).status_code == 404
        if postgresql_engine.url.database == "control_center_feat_watchdog_reporting":
            backend = Path(__file__).resolve().parents[2]
            config = Config(str(backend / "alembic.ini"))
            config.set_main_option("script_location", str(backend / "migrations"))
            with pytest.raises(RuntimeError, match="Device software records exist"):
                command.downgrade(config, "20261207_0065")
            assert api.get(admin).json()["policy"]["listing"] == "off"
    finally:
        with Session(postgresql_engine) as session:
            for model in (DeviceSoftware, DeviceWatchdogStatus, WorkerDeviceCredential, TeamDeviceAccess, Device):
                session.execute(delete(model).where(model.device_id.in_([first, second])))
            session.execute(delete(Team).where(Team.team_id == team))
            session.commit()
