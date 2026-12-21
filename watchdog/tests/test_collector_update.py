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
    from siyu_guard.reporting import next_report_sequence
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
    assert next_report_sequence(root, clock=lambda: 123) == 123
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


@pytest.fixture
def dedicated(device, monkeypatch):
    root, folder, plan, rows, calls, sync = device
    items = read_json(root/"config.json", {})["items"]
    profiles = ["1"*32, "2"*32]
    for n, item in enumerate(items):
        item.update(id=str(n), bit_browser_id=profiles[n], restart=True)
    write_json(root/"config.json", {"items":items})
    processes = {r["browserId"]:[n+101, 900] for n,r in enumerate(rows)}
    monkeypatch.setattr(ext, "collector_processes", lambda folder, config:dict(processes))
    def close(profile):
        pending = read_json(root/ext.RECORD, {})["rolling"]
        assert rows[profiles.index(profile)]["browserId"] in pending["sent"]
        calls.append(profile)
        return "closing"
    monkeypatch.setattr(ext, "close_bit_window", close)
    args = [str(folder), str(root.parent/"old"), "--idle-reopen", ",".join(profiles)]
    assert ext.bind_cli(root, args[:3] + [profiles[0]]) == 1
    assert ext.bind_cli(root, args) == 0
    assert sync()["state"] == "updating"
    acknowledge(folder, rows)
    assert sync()["state"] == "updating"
    original = rows[0]["updateTicket"]
    assert sync()["state"] == "updating"
    assert read_json(folder/SIGNAL, {})["ticket"] != original
    assert calls.count("download") == 1 and not set(profiles).intersection(calls)
    return profiles, processes


def test_dedicated_roll_waits_for_fresh_ticket_and_new_process_for_each_window(device, dedicated):
    root, folder, plan, rows, calls, sync = device
    profiles, processes = dedicated
    assert sync()["state"] == "updating"  # still reporting old ticket
    acknowledge(folder, rows[:1])
    assert sync()["state"] == "updating"
    assert calls.count(profiles[0]) == 1
    rows[0]["online"] = False
    assert sync()["state"] == "updating"
    rows[0].update(online=True, extensionVersion="0.4.7", state="ready")
    assert sync()["state"] == "review"  # version only, original process
    assert profiles[1] not in calls
    processes[rows[0]["browserId"]] = [101, 999]  # same PID reused
    rows[0]["state"] = "paused"
    assert sync()["state"] == "updating"
    assert read_json(folder/SIGNAL, {})["phase"] == "activate"
    assert sync()["state"] == "updating"  # not released yet
    assert profiles[1] not in calls
    rows[0].pop("updateTicket")  # the user's previous manual pause is not cleared
    rows[1]["hasActiveTask"] = True
    assert sync()["state"] == "busy"
    rows[1]["hasActiveTask"] = False
    assert sync()["state"] == "updating"
    assert read_json(folder/SIGNAL, {})["windows"] == [rows[1]["browserId"]]
    assert profiles[1] not in calls
    acknowledge(folder, rows[1:])
    assert sync()["state"] == "updating"
    assert calls.count(profiles[1]) == 1
    processes[rows[1]["browserId"]] = [777, 999]
    rows[1].update(extensionVersion="0.4.7")
    assert sync()["state"] == "updating"
    assert read_json(folder/SIGNAL, {})["phase"] == "activate"
    rows[1].pop("updateTicket")
    rows[1]["state"] = "ready"
    assert sync() == dict(version="0.4.7", running=True, state="current")
    assert not (folder/SIGNAL).exists()
    assert "rolling" not in read_json(root/ext.RECORD, {})
    assert sync()["state"] == "current"
    assert [v for v in calls if v in profiles] == profiles


@pytest.mark.parametrize("case", [
    "config", "device", "policy", "revoked", "expired", "auto-off", "offline", "busy", "pending-open",
    "stopped", "release", "digest", "heartbeat", "moved", "extra-window", "active-on-last-observation",
    "profile-changed-on-last-observation", "changed-after-commit", "changed-during-process-check",
    "persist", "tampered-file"
])
def test_never_close_without_final_idle_and_authority(device, dedicated, case, monkeypatch):
    root, folder, plan, rows, calls, sync = device
    profiles, processes = dedicated
    acknowledge(folder, rows[:1])
    entry = plan["releases"][COLLECTOR]
    def change_config():
        config = read_json(root/"config.json", {})
        config["items"][0]["bit_browser_id"] = "9"*32
        write_json(root/"config.json", config)
    if case == "config": change_config()
    if case == "device": write_json(root/"report-config.json", {"device_id":"other"})
    if case == "policy": plan["policy"]["revision"] += 1
    if case == "revoked": entry["approved"] = False
    if case == "expired": entry["until"] = 1
    if case == "auto-off": plan["policy"]["clients"][COLLECTOR]["auto_update"] = False
    if case == "offline": rows[1]["online"] = False
    if case == "busy": rows[0]["hasActiveTask"] = True
    if case == "pending-open": write_json(root/"bit-open-pending.json", {"0":profiles[0]})
    if case == "stopped": (root/"stopped").touch()
    if case == "release": entry["version"] = "0.4.8"
    if case == "digest": entry["sha256"] = "b"*64
    if case == "heartbeat": rows[0].pop("updateTicket")
    if case == "moved": processes[rows[0]["browserId"]] = [333, 800]
    if case == "extra-window": processes.clear()
    if case == "tampered-file": (folder/"background.js").write_text("changed")
    if case in ("active-on-last-observation", "profile-changed-on-last-observation"):
        count = []
        def observe(*args):
            count.append(1)
            if len(count) == 2:
                if case == "active-on-last-observation": rows[1]["hasActiveTask"] = True
                else: change_config()
            return rows, ""
        monkeypatch.setattr(ext, "collector_windows", observe)
    if case == "changed-during-process-check":
        def inspect_processes(*args):
            if read_json(root/ext.RECORD, {})["rolling"]["sent"]:
                change_config()
            return dict(processes)
        monkeypatch.setattr(ext, "collector_processes", inspect_processes)
    if case in ("persist", "changed-after-commit"):
        save = ext._save
        def intercept(path, data):
            if path == root/ext.RECORD and case == "persist":
                raise OSError("disk full")
            save(path, data)
            if path == root/ext.RECORD: change_config()
        monkeypatch.setattr(ext, "_save", intercept)
    if case == "device":
        with pytest.raises(ValueError, match="Device binding changed"):
            sync()
    else:
        assert sync()["state"] != "current"
    assert not set(profiles).intersection(calls)


@pytest.mark.parametrize("reply", ["unknown", "failed", "crash"])
def test_lost_close_ack_never_replayed_on_restart(device, dedicated, monkeypatch, reply):
    root, folder, plan, rows, calls, sync = device
    profiles, processes = dedicated
    acknowledge(folder, rows[:1])
    def uncertain(key):
        calls.append(key)
        if reply == "crash":
            raise SystemExit
        return reply
    monkeypatch.setattr(ext, "close_bit_window", uncertain)
    if reply == "crash":
        with pytest.raises(SystemExit):
            sync()
    else:
        assert sync()["state"] == "review"
    ext.recover_startup(root)
    assert sync()["state"] == "updating"
    now = time.time()
    monkeypatch.setattr(ext.time, "time", lambda:now+310)
    assert sync()["state"] == "review"
    assert [v for v in calls if v in profiles] == profiles[:1]


def test_bit_reopen_only_accepts_exact_folder_and_profile_set(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from siyu_guard import probes
    windows = [dict(browser_id="a"*32, bit_browser_id="1"*32)]
    process = SimpleNamespace(info={"name":"BitBrowser.exe"}, pid=7, create_time=lambda:12.5)
    argv = ["--user-data-dir=C:/bit/"+"1"*32, "--load-extension="+str(tmp_path)]
    process.cmdline = lambda:argv
    procs = [process]
    monkeypatch.setattr(probes.psutil,"process_iter",lambda fields:procs)
    assert probes.collector_processes(tmp_path,windows) == {"a"*32:[7,12.5]}
    assert not probes.collector_processes(tmp_path/"another",windows)
    procs.append(process)
    assert not probes.collector_processes(tmp_path,windows)
    procs.pop()
    argv[0] += "0"
    assert not probes.collector_processes(tmp_path,windows)
    argv[0] = "--user-data-dir=C:/bit/"+"2"*32
    assert not probes.collector_processes(tmp_path,windows)
    argv.append("https://example.invalid/"+"1"*32)
    assert not probes.collector_processes(tmp_path,windows)


def test_bit_close_is_single_local_request_without_open_or_force(monkeypatch):
    from siyu_guard import probes
    calls = []
    def post(self, url, **kw):
        calls.append((url,kw))
        raise httpx.TimeoutException("reply lost")
    monkeypatch.setattr(httpx.Client, "post", post)
    assert probes.close_bit_window("../anything") == "failed"
    assert probes.close_bit_window("1"*32) == "unknown"
    assert calls == [("http://127.0.0.1:54345/browser/close",{"json":{"id":"1"*32}})]


def test_invalid_signature_does_not_pause_or_replace(device):
    _, folder, plan, _, calls, sync = device
    plan["releases"][COLLECTOR]["release.sig"] = "AA=="
    assert sync()["state"] == "failed"
    assert "download" not in calls and not (folder/SIGNAL).exists()
    assert read_json(folder/"manifest.json", {})["version"] == "0.4.6"
