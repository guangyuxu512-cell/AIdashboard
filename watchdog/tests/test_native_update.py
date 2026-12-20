import base64
import hashlib
import io
import json
import time
import zipfile
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from siyu_guard import native_update as n
from siyu_guard.storage import guard_config, read_json, write_json


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "guard"
    roaming = tmp_path / "roaming"
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setattr(n, "DEFAULT", tmp_path / "apps")
    monkeypatch.setattr(n, "electron_main_presence", lambda path: "absent")
    plan = {"device": str(uuid4()), "policy": {"revision": 8, "clients": {}}, "releases": {}}
    write_json(root / "report-config.json", {"device_id": plan["device"]})
    launched, queued = [], []
    def run(allowed=True):
        return n.synchronize_clients(root, plan, lambda product: allowed,
            lambda product, meta: queued.append(product) or "updating", launched.append)
    return SimpleNamespace(root=root, roaming=roaming, plan=plan, launched=launched, queued=queued, run=run)


def package(env, patch, product, *, cache=True, unsafe=False):
    _, name, exe, _, _ = n.APPS[product]
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    patch.setitem(n.APPS, product, (*n.APPS[product][:4], base64.b64encode(pub).decode()))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(exe, b"program")
        z.writestr("resources/app.asar", b"code")
        if unsafe:
            z.writestr("../escape", b"no")
    blob = buf.getvalue()
    digest = hashlib.sha256(blob).hexdigest()
    meta = {"schema_version": 1, "sequence": 19, "platform": "windows-x86_64",
            "version": "0.1.54", "size": len(blob), "sha256": digest,
            "exe_sha256": hashlib.sha256(b"program").hexdigest(), "asar_sha256": hashlib.sha256(b"code").hexdigest()}
    if product == "workstation":
        meta.update(version="0.6.0-dev.123", helper_tree_sha256="a"*64, app_tree_sha256="b"*64)
    raw = json.dumps(meta).encode()
    entry = {"manifest.json": base64.b64encode(raw).decode(), "manifest.sig": base64.b64encode(key.sign(raw)).decode(),
             "approved": True, "sha256": digest, "until": time.time()+300, "version": meta["version"]}
    env.plan["releases"][product] = entry
    env.plan["policy"]["clients"][product] = {"mode": "managed", "auto_update": True, "restart": True}
    if cache:
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=blob))) as client:
            n._fetch(env.root, product, meta, "https://test.invalid", client)
    return SimpleNamespace(exe=n.DEFAULT/name/exe, data=env.roaming/name, entry=entry, digest=digest, meta=meta, sign=key.sign,
                           selection=env.root/("managed-"+product+".json"))


def live(env, patch, product):
    app = package(env, patch, product)
    app.exe.parent.mkdir(parents=True)
    app.exe.write_bytes(b"bootstrap")
    item = {"id": "local", "kind": n.APPS[product][0], "path": str(app.exe), "enabled": True, "restart": False}
    write_json(env.root/"config.json", {"items": [item]})
    patch.setattr(n, "electron_main_presence", lambda path: "running")
    process = SimpleNamespace(exe=lambda: str(app.exe), create_time=lambda: 100, cmdline=lambda: [str(app.exe)])
    patch.setattr(n.psutil, "Process", lambda pid: process)
    app.report = {"version": 1, "product": product, "processId": 42, "executablePath": str(app.exe),
                  "processStartedAt": 100, "observedAt": time.time()*1000, "idle": True,
                  "appVersion": "0.1.53" if product == "sourcing" else "0.6.0-dev.122"}
    write_json(app.data/"watchdog-activity.json", {**app.report, "activeCount": 0, "uncertain": False})
    return app


@pytest.mark.parametrize("product", list(n.APPS))
def test_opt_in_verified_install_and_off_preserves_everything(setup, monkeypatch, product):
    env = setup
    assert env.run()[product]["state"] == "local"
    app = package(env, monkeypatch, product)
    assert env.run(False)[product]["state"] == "waiting"
    assert not app.exe.exists() and not env.launched
    assert env.run()[product]["state"] == "updating"
    assert env.launched == [str(app.exe)]
    assert env.run()[product]["state"] == "not_running"
    assert guard_config(env.root)["items"][0]["restart"]
    assert n.verified_seed(env.root, product, app.exe)
    with monkeypatch.context() as m:
        m.setattr(n, "electron_main_presence", lambda path: "running")
        m.setattr(n, "_live", lambda *args: {"appVersion": app.meta["version"], "idle": True,
            "processId": 1, "processStartedAt": 1, "executablePath": str(app.exe)})
        write_json(app.data / "watchdog-activity.json", {"version": 1, "processId": 1,
            "processStartedAt": 1, "executablePath": str(app.exe), "activeCount": 0, "uncertain": False})
        assert env.run()[product]["state"] == "current"
        app.entry["sha256"] = "0"*64
        assert env.run()[product]["state"] == "unverified"
        # A first installation has a signed seed but no native update-state.json yet.
        app.entry["sha256"] = app.digest
        app.entry["version"] = "1.0.0"
        newer = {**app.meta, "version": "1.0.0"}
        raw = json.dumps(newer).encode()
        app.entry["manifest.json"] = base64.b64encode(raw).decode()
        app.entry["manifest.sig"] = base64.b64encode(app.sign(raw)).decode()
        assert env.run()[product]["state"] == "unverified"
        assert "offer" not in read_json(app.selection, {})
    (app.exe.parent/"resources/app.asar").write_bytes(b"changed")
    assert not guard_config(env.root)["items"]
    assert env.run()[product]["state"] == "unverified"
    env.plan["policy"]["clients"][product] = {"mode": "off"}
    assert env.run()[product]["state"] == "off"
    assert app.exe.exists() and len(env.launched) == 1 and not env.queued


@pytest.mark.parametrize("product", list(n.APPS))
def test_live_client_requires_current_process_and_new_permit(setup, monkeypatch, product):
    env = setup
    app = live(env, monkeypatch, product)
    original = (env.root/"config.json").read_bytes()
    assert env.run()[product]["state"] == "bootstrap"
    report = app.data/"watchdog-client.json"
    write_json(report, {**app.report, "processStartedAt": 96})
    assert env.run()[product]["state"] == "bootstrap"
    write_json(report, {**app.report, "idle": False})
    assert env.run()[product]["state"] == "busy"
    write_json(report, app.report)
    assert env.run()[product]["state"] == "updating"
    assert "permit" not in read_json(app.selection, {})["offer"]
    request = {"nonce": str(uuid4()), "device": env.plan["device"], "revision": 8, "digest": app.digest}
    write_json(report, {**app.report, "request": request})
    env.run(False)
    assert "permit" not in read_json(app.selection, {})["offer"]
    env.run()
    assert read_json(app.selection, {})["offer"]["permit"] == request["nonce"]
    for change in ({"device": str(uuid4())}, {"revision": 7}, {"digest": "a"*64}):
        write_json(report, {**app.report, "request": {**request, **change}})
        env.run()
        assert "permit" not in read_json(app.selection, {})["offer"]
    app.entry["until"] = time.time()-1
    assert env.run()[product]["state"] == "waiting"
    assert "offer" not in read_json(app.selection, {})
    env.plan["policy"]["clients"][product]["auto_update"] = False
    assert env.run()[product]["state"] == "ready"
    write_json(env.root/"report-config.json", {"device_id": str(uuid4())})
    env.run()
    assert read_json(app.selection, {})["mode"] == "off"
    assert (env.root/"config.json").read_bytes() == original and not env.launched


def test_task_evidence_takes_priority_over_idle_and_rejects_failed_version(setup, monkeypatch):
    env = setup
    app = live(env, monkeypatch, "sourcing")
    write_json(app.data/"watchdog-client.json", app.report)
    for change, state in [({"activeCount": 2}, "busy"), ({"uncertain": True}, "review"),
                          ({"processStartedAt": 10}, "review"), ({}, "rolled_back")]:
        write_json(app.data/"watchdog-activity.json", {**app.report, "activeCount": 0, "uncertain": False, **change})
        write_json(app.data/"data/update-state.json", {"schema": 1, "acceptedSequence": 0,
            "rejectedDigest": app.digest, "root": str(app.exe.parent/".1688-updates")})
        assert env.run()["sourcing"]["state"] == state
        assert "offer" not in read_json(app.selection, {})


def test_no_install_over_existing_profile_or_unknown_process(setup, monkeypatch):
    app = package(setup, monkeypatch, "sourcing")
    app.data.mkdir(parents=True)
    package(setup, monkeypatch, "workstation", cache=False)
    both = setup.run()
    assert both["sourcing"]["state"] == "review" and setup.queued == ["workstation"]
    monkeypatch.setattr(n, "electron_main_presence", lambda path: "unknown")
    assert setup.run()["workstation"]["state"] == "review"
    assert setup.queued == ["workstation"] and not setup.launched


def test_signature_or_unsafe_zip_blocks_only_that_client(setup, monkeypatch):
    a = package(setup, monkeypatch, "sourcing", unsafe=True)
    b = package(setup, monkeypatch, "workstation")
    assert setup.run()["sourcing"]["state"] == "failed"
    assert setup.launched == [str(b.exe)] and not a.exe.exists()
    a.entry["manifest.sig"] = b.entry["manifest.sig"]
    assert setup.run()["sourcing"]["state"] == "failed"
    assert not a.exe.exists()


@pytest.mark.parametrize("code", [200, 302, 504])
def test_download_error_cannot_replace_cache(setup, monkeypatch, code):
    app = package(setup, monkeypatch, "sourcing")
    cached = n._cache(setup.root, "sourcing")
    before = cached.read_bytes()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(code, content=b"bad"))) as client:
        with pytest.raises((httpx.HTTPStatusError, ValueError)):
            n._fetch(setup.root, "sourcing", app.meta, "https://test.invalid", client)
    assert cached.read_bytes() == before


@pytest.mark.skipif(n.os.name != "nt", reason="Windows sharing modes")
def test_busy_selection_retries_only_the_same_rename(tmp_path, monkeypatch):
    target = tmp_path/"managed-sourcing.json"
    write_json(target, {"mode": "managed"})
    replace = n.os.replace
    attempts = []

    def denied(src, dst):
        attempts.append((src, dst))
        if len(attempts) != 3:
            raise PermissionError("in use")
        replace(src, dst)

    monkeypatch.setattr(n.os, "replace", denied)
    write_json(target, {"mode": "off"})
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert read_json(target, {}) == {"mode": "off"}
    with pytest.raises(PermissionError):
        write_json(target, {"mode": "managed"})
    assert len(attempts) == 7 and len(set(attempts[3:])) == 1
    assert read_json(target, {}) == {"mode": "off"} and list(tmp_path.iterdir()) == [target]
