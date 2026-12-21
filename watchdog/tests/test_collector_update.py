import base64
import hashlib
import json
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from siyu_guard import collector_update as ext, software_manager as manager, software_release as release
from siyu_guard.software_release import COLLECTOR, SIGNAL
from siyu_guard.storage import read_json, write_json


def sign_extension(folder, version, publisher, private, archive):
    manifest = folder / "manifest.json"
    if not manifest.exists():
        entry = "background.js" if version == "0.4.6" else "background.js?v=" + version
        write_json(manifest, {"manifest_version":3, "name":"抖音商品 SKU 读取", "version":version,
                              "background":{"service_worker":entry}})
        (folder / "background.js").write_text("// " + version)
    with zipfile.ZipFile(archive, "w") as package:
        for path in folder.rglob("*"):
            if path.is_file():
                package.write(path, path.relative_to(folder).as_posix())
    digest = lambda data: hashlib.sha256(data).hexdigest()
    meta = {"schema":1, "product":COLLECTOR, "algorithm":"RSA3072-SHA256",
            "commit":"c"*40, "version":version, "keySha256":digest(publisher),
            "bytes":archive.stat().st_size, "sha256":digest(archive.read_bytes()),
            "manifestSha256":digest(manifest.read_bytes()), "installTreeSha256":release.application_tree_digest(folder)}
    raw = json.dumps(meta).encode()
    files = {"release.json":raw, "release.sig":private.sign(raw, padding.PKCS1v15(), hashes.SHA256()),
             "publisher.pub.xml":publisher}
    for name, value in files.items():
        (archive.parent/name).write_bytes(value)
    return dict(approved=True, version=version, sha256=meta["sha256"], until=time.time()+600,
                **{k:base64.b64encode(v).decode() for k,v in files.items()})


@pytest.fixture
def device(tmp_path, monkeypatch):
    from app.local_config import WindowsDpapiTokenProtector
    private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    modulus = base64.b64encode(private.public_key().public_numbers().n.to_bytes(384, "big"))
    key = b"<RSAKeyValue><Modulus>"+modulus+b"</Modulus><Exponent>AQAB</Exponent></RSAKeyValue>"
    monkeypatch.setitem(release.PUBLISHERS, COLLECTOR, hashlib.sha256(key).hexdigest())
    folder = tmp_path / "extension"
    root = tmp_path / "guard"
    for name in ("old", "new", "guard"):
        (tmp_path/name).mkdir()
    sign_extension(folder, "0.4.6", key, private, tmp_path/"old"/"release.zip")
    assert ext.bind(root, folder, tmp_path/"old", True)
    offer = sign_extension(tmp_path/"next", "0.4.7", key, private, tmp_path/"new"/"release.zip")
    policy = dict(revision=7, listing="local", auto_update=False, restart=False, guard_update=False,
                  clients={COLLECTOR:dict(mode="managed", auto_update=True, restart=False)})
    plan = dict(device="test", policy=policy, releases={COLLECTOR:offer})
    write_json(root/"report-config.json", {"device_id":"test"})
    rows = [dict(browserId=c*32, online=True, state="ready", hasActiveTask=False, extensionVersion="0.4.6")
            for c in ("a", "b")]
    items = [dict(kind="plugin", enabled=True, bit_browser_id=str(i), browser_id=row["browserId"],
                  url="https://example.invalid", protected_token="test") for i,row in enumerate(rows)]
    write_json(root/"config.json", {"items":items})
    monkeypatch.setattr(WindowsDpapiTokenProtector, "unprotect", lambda self,value:"fixture")
    monkeypatch.setattr(ext, "collector_windows", lambda *args:(rows, ""))
    monkeypatch.setattr(ext, "bit_window_presence", lambda key:"running")
    monkeypatch.setattr(manager.native_update, "synchronize_clients", lambda *args:{})
    calls = []

    def handle(request):
        if request.method == "PUT":
            calls.append("receipt")
            return httpx.Response(204)
        if request.url.path.endswith("/software"):
            return httpx.Response(200, json=plan)
        assert request.url.path.endswith("/"+COLLECTOR+"/"+offer["sha256"])
        calls.append("download")
        return httpx.Response(200, content=(tmp_path/"new"/"release.zip").read_bytes())

    def sync():
        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            result = manager.synchronize(root, "https://example.invalid", {"X-Device-ID":"test"}, 123, client)
        return result["clients"][COLLECTOR]

    return root, folder, plan, rows, calls, sync


def acknowledge(folder, rows):
    marker = read_json(folder/SIGNAL, {})
    for row in rows:
        row.update(state="paused", updateTicket=marker["ticket"])


@pytest.mark.parametrize("entry", ["background.js", "background.js?v=0.4.6", "other.js?v=0.4.7"])
def test_wrong_worker_url_rejected_even_when_tree_and_manifest_match(tmp_path, entry):
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"manifest_version":3, "name":"抖音商品 SKU 读取", "version":"0.4.7",
                          "background":{"service_worker":entry}})
    (tmp_path / "background.js").write_text("// worker")
    meta = dict(product=COLLECTOR, version="0.4.7",
                manifestSha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                installTreeSha256=release.application_tree_digest(tmp_path))
    assert not release.verified(tmp_path, meta)


def test_only_two_matching_idle_receipts_switch_in_place(device):
    root, folder, plan, rows, calls, sync = device
    original = (root/"config.json").read_bytes()
    assert sync()["state"] == "updating"
    acknowledge(folder, rows[:1])
    assert sync()["state"] == "updating"
    assert read_json(folder/"manifest.json", {})["version"] == "0.4.6"
    acknowledge(folder, rows)
    rows[0]["hasActiveTask"] = True
    assert sync()["state"] == "busy"
    rows[0]["hasActiveTask"] = False
    assert sync()["state"] == "updating"
    assert read_json(folder/"manifest.json", {})["version"] == "0.4.7"
    assert read_json(folder/SIGNAL, {})["phase"] == "activate"
    rows[0]["extensionVersion"] = "0.4.7"
    assert sync()["version"] is None
    rows[1]["extensionVersion"] = "0.4.7"
    assert sync() == dict(version="0.4.7", running=True, state="current")
    assert calls.count("download") == 1 and not (folder/SIGNAL).exists()
    assert (root/"config.json").read_bytes() == original


@pytest.mark.parametrize("case", ["busy", "offline", "legacy", "disabled", "off", "unbound", "tamper", "expired"])
def test_not_eligible_never_downloads_or_stops_windows(device, case):
    root, folder, plan, rows, calls, sync = device
    option = plan["policy"]["clients"][COLLECTOR]
    if case == "busy": rows[1]["hasActiveTask"] = True
    if case == "offline": rows[0]["online"] = False
    if case == "legacy": rows[0].pop("extensionVersion")
    if case == "disabled": option["auto_update"] = False
    if case == "off": option["mode"] = "off"
    if case == "unbound": (root/ext.RECORD).unlink()
    if case == "tamper": (folder/"extra.js").write_text("changed")
    if case == "expired": plan["releases"][COLLECTOR]["until"] = 1
    assert sync()["state"] in ("busy", "review", "bootstrap", "ready", "off", "unverified", "waiting")
    assert calls == ["receipt"] and not (folder/SIGNAL).exists()


def test_changed_policy_rejects_stale_ticket_and_no_hot_reload_by_default(device):
    root, folder, plan, rows, _, sync = device
    assert ext.bind(root, folder, root.parent/"old", False)
    sync()
    acknowledge(folder, rows)
    plan["policy"]["revision"] += 1
    assert sync()["state"] == "updating"
    assert read_json(folder/SIGNAL, {})["ticket"] != rows[0]["updateTicket"]
    acknowledge(folder, rows)
    sync()
    assert read_json(folder/SIGNAL, {})["live"] is False
    assert sync()["state"] == "pending_exit"


@pytest.mark.parametrize("offline", [False, True])
def test_process_interruption_restores_signed_original_without_repeating(device, monkeypatch, offline):
    root, folder, plan, rows, calls, sync = device
    sync()
    acknowledge(folder, rows)
    rename = Path.rename
    def stop(path, dest):
        if path.name == "candidate":
            raise SystemExit()
        return rename(path, dest)
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "rename", stop)
        with pytest.raises(SystemExit):
            sync()
    assert (root/ext.JOURNAL).exists()
    if offline:
        ext.recover_startup(root)
        assert not (root/ext.JOURNAL).exists() and folder.is_dir()
    assert sync()["state"] == "rolled_back"
    assert sync()["state"] == "rolled_back"
    assert read_json(folder/"manifest.json", {})["version"] == "0.4.6"
    assert not (folder/SIGNAL).exists() and calls.count("download") == 1


def test_new_machine_stages_only_the_approved_tree_and_waits_for_bit(device, monkeypatch):
    root, _, plan, _, calls, sync = device
    target = root.parent / "fresh" / "抖音采集插件"
    monkeypatch.setattr(ext, "DEFAULT", target)
    (root/ext.RECORD).unlink()
    write_json(root/"config.json", {"items": []})
    offer = plan["releases"][COLLECTOR]
    approved = offer["sha256"]
    offer["sha256"] = "0"*64
    assert sync()["state"] == "unverified"
    assert not target.exists() and "download" not in calls
    offer["sha256"] = approved
    assert sync() == dict(version=None, running=None, state="bootstrap")
    assert read_json(target/"manifest.json", {})["version"] == "0.4.7"
    assert read_json(root/ext.RECORD, {})["live"] is False
    assert sync()["state"] == "bootstrap" and calls.count("download") == 1


def test_invalid_signature_does_not_pause_or_replace(device):
    _, folder, plan, _, calls, sync = device
    plan["releases"][COLLECTOR]["release.sig"] = "AA=="
    assert sync()["state"] == "failed"
    assert "download" not in calls and not (folder/SIGNAL).exists()
    assert read_json(folder/"manifest.json", {})["version"] == "0.4.6"
