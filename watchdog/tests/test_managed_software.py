import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from siyu_guard import __version__, listing_update as lu, software_manager as manager, software_release as release
from siyu_guard.reporting import next_report_sequence
from siyu_guard.storage import write_json, guard_config
from siyu_guard.software_release import EXECUTABLES, LISTING, GUARD, verify_offer, verified


@pytest.fixture
def bundle(tmp_path, monkeypatch, request):
    folder = tmp_path / "source"
    program = folder / EXECUTABLES[LISTING]
    package = folder / "resources/app/package.json"
    package.parent.mkdir(parents=True)
    program.write_bytes(b"sample")
    info = {"name":"jushuitan-douyin-publisher", "version":"0.3.63", "main":"dist/main.cjs",
            "siyuWatchdogDiagnostic":1, "siyuWatchdogUpdate":1, **getattr(request, "param", {})}
    write_json(package, info)
    (package.parent / "dist").mkdir()
    (package.parent / "dist/main.cjs").write_bytes(b"example")
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as z:
        for p in folder.rglob("*"):
            if p.is_file():
                z.write(p, "聚水潭抖音上架/" + p.relative_to(folder).as_posix())
    blob = content.getvalue()
    private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    key = private.public_key().public_numbers()
    b64 = lambda value: base64.b64encode(value).decode("ascii")
    xml = ("<RSAKeyValue><Modulus>" + b64(key.n.to_bytes(384, "big"))
           + "</Modulus><Exponent>AQAB</Exponent></RSAKeyValue>").encode()
    sha = lambda value: hashlib.sha256(value).hexdigest()
    monkeypatch.setitem(release.PUBLISHERS, LISTING, sha(xml))
    meta = {"schema":1, "version":info["version"], "product":LISTING, "algorithm":"RSA3072-SHA256",
            "commit":"a"*40, "keySha256":sha(xml), "bytes":len(blob), "sha256":sha(blob),
            "exeSha256":sha(program.read_bytes()), "appTreeSha256":release.application_tree_digest(package.parent),
            "installTreeSha256":release.application_tree_digest(folder)}
    raw = json.dumps(meta).encode()
    offer = {"approved":True, "version":meta["version"], "release.json":b64(raw),
             "release.sig":b64(private.sign(raw, padding.PKCS1v15(), hashes.SHA256())), "publisher.pub.xml":b64(xml)}
    return folder, meta, blob, offer


def test_package_pin_signature_identity_and_corruption(bundle, tmp_path):
    folder, meta, blob, offer = bundle
    assert verify_offer(LISTING, offer) == meta
    with pytest.raises(ValueError):
        verify_offer(GUARD, offer)
    with pytest.raises(InvalidSignature):
        verify_offer(LISTING, {**offer, "release.json":"e30="})
    client = httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200, content=blob)))
    stage = manager._stage(client, "https://example.invalid", tmp_path, meta)
    assert verified(stage, meta)
    (stage/"external.dll").write_bytes(b"changed")
    with pytest.raises(ValueError):
        manager._stage(client, "https://example.invalid", tmp_path, meta)
    bad = httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200, content=blob[:-1])))
    with pytest.raises(ValueError):
        manager._stage(bad, "https://example.invalid", tmp_path/"broken", meta)
    assert not (tmp_path/"broken"/".update-listing-tool"/"candidate").exists()


def test_bad_archive_entry_is_not_extracted(tmp_path):
    archive = tmp_path / "sample.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("聚水潭抖音上架/../bad",b"outside")
    with pytest.raises(ValueError):
        release.unpack(archive, tmp_path/"candidate", dict(product=LISTING,
            bytes=archive.stat().st_size,sha256=hashlib.sha256(archive.read_bytes()).hexdigest()))
    assert not (tmp_path/"bad").exists()


def policy(mode):
    return dict(listing=mode,revision=1,auto_update=mode=="managed",restart=False,guard_update=False)


def test_default_and_off_keep_existing_items_and_do_not_download(tmp_path,monkeypatch):
    monkeypatch.setenv("APPDATA",str(tmp_path))
    assert next_report_sequence(tmp_path, clock=lambda: 7) == 7
    exe = tmp_path/"publisher.exe"
    item = dict(kind="listing",path=str(exe),enabled=True,restart=True,id="old")
    other = dict(kind="sourcing",id="other")
    write_json(tmp_path/"config.json",{"items":[item,other]})
    write_json(tmp_path/"report-config.json", {"device_id":"test"})
    original = (tmp_path/"config.json").read_bytes()
    for mode in ("local","off","managed","local"):
        sent = []
        def handle(request):
            if request.method == "PUT":
                sent.append(json.loads(request.content))
                return httpx.Response(204)
            assert request.url.path == "/api/v1/worker/software"
            return httpx.Response(200,json=dict(device="test",policy=policy(mode),releases={}))
        report = manager.synchronize(tmp_path,"https://example.invalid",{"X-Device-ID":"test"},7,
                                     httpx.Client(transport=httpx.MockTransport(handle)))
        assert sent == [report] and report["guard"] == __version__
        assert str(tmp_path) not in str(report)
        items = guard_config(tmp_path)["items"]
        assert other in items and (tmp_path/"config.json").read_bytes() == original
        if mode=="off":
            assert items==[other]
        elif mode=="managed":
            assert items[-1]["restart"] is False
        else:
            assert item in items


def test_idle_update_rollback_and_recovery_after_interruption(tmp_path,monkeypatch,bundle):
    folder, meta, _, _ = bundle
    exe=tmp_path/"active"/EXECUTABLES[LISTING]
    monkeypatch.setattr(lu,"DEFAULT_LISTING",exe)
    monkeypatch.setenv("APPDATA",str(tmp_path/"userdata"))
    monkeypatch.setattr(lu,"process_presence",lambda path:"absent")
    write_json(tmp_path/"report-config.json", {"device_id":"test"})
    manager._selection(tmp_path,"test",policy("managed"))
    assert lu.switch(tmp_path,"managed-listing",exe,folder,meta,lambda:False)=="waiting"
    assert folder.exists() and not exe.exists()
    monkeypatch.setattr(lu.subprocess,"Popen",lambda *args,**kwargs: (_ for _ in ()).throw(OSError("spawn")))
    assert lu.switch(tmp_path,"managed-listing",exe,folder,meta,lambda:True)=="rolled_back"
    assert not exe.exists() and not (tmp_path/"listing-switch.json").exists()
    assert not guard_config(tmp_path)["items"]
    assert (tmp_path/"active.rejected").exists()


def test_interrupted_swap_restores_only_verified_previous_tree(tmp_path,monkeypatch,bundle):
    folder, meta, _, _ = bundle
    exe=tmp_path/"active"/EXECUTABLES[LISTING]
    write_json(tmp_path/"config.json",{"items":[dict(id="app",kind="listing",path=str(exe),enabled=True)]})
    monkeypatch.setattr(lu,"process_presence",lambda path:"absent")
    folder.rename(tmp_path/"active.previous")
    job=dict(path=str(exe),key="app",previous=meta,next=meta,committed=False)
    write_json(tmp_path/"listing-switch.json",job)
    assert lu.recover_switch(tmp_path)=="rolled_back" and verified(exe.parent,meta)
    write_json(tmp_path/"listing-switch.json",{**job,"committed":True,"pid":100})
    monkeypatch.setenv("APPDATA",str(tmp_path))
    assert lu.recover_switch(tmp_path)=="review" and exe.exists()


def test_unknown_busy_and_uncertain_never_send_quit(tmp_path,monkeypatch,bundle):
    folder,meta,_,_=bundle
    exe=folder/EXECUTABLES[LISTING]
    record = dict(version=1,executablePath=str(exe),processId=42,processStartedAt=20,appVersion=meta["version"],
                  executableSha256=meta["exeSha256"],appTreeSha256=meta["appTreeSha256"])
    for fields in ({},{"activeCount":1,"uncertain":False},{"activeCount":0,"uncertain":True}):
        write_json(tmp_path/"watchdog-activity.json",{**record,**fields})
        assert not lu._retire(exe,tmp_path,meta)
        assert not (tmp_path/"watchdog-update-request.json").exists()


def test_device_rebind_and_changed_server_choice_stop_switching(tmp_path,monkeypatch,bundle):
    _, meta, blob, offer = bundle
    monkeypatch.setenv("APPDATA",str(tmp_path/"data"))
    monkeypatch.setattr(lu,"DEFAULT_LISTING",tmp_path/"new"/EXECUTABLES[LISTING])
    write_json(tmp_path/"report-config.json", {"device_id":"a"})
    assert next_report_sequence(tmp_path, clock=lambda: 3) == 3
    calls = []
    def handle(request):
        calls.append(request.method)
        if request.method == "PUT":
            return httpx.Response(204)
        if request.url.path.endswith(meta["sha256"]):
            return httpx.Response(200,content=blob)
        mode="managed" if len(calls)==1 else "off"
        return httpx.Response(200,json={"device":"a","policy":policy(mode),"releases":{LISTING:offer}})
    client=httpx.Client(transport=httpx.MockTransport(handle))
    result=manager.synchronize(tmp_path,"https://example.invalid",{"X-Device-ID":"a"},3,client)
    assert result["listing_state"]=="waiting" and not lu.DEFAULT_LISTING.exists()
    write_json(tmp_path/"report-config.json", {"device_id":"b"})
    with pytest.raises(ValueError):
        manager.synchronize(tmp_path,"https://example.invalid",{"X-Device-ID":"a"},3,client)
    assert guard_config(tmp_path)["items"] == []


@pytest.mark.parametrize("change", ["new-heartbeat", "rebound", "damaged", "missing"])
def test_slow_update_does_not_send_stale_observations(tmp_path, monkeypatch, change):
    device = tmp_path / "report-config.json"
    write_json(device, {"device_id": "a"})
    sequence = next_report_sequence(tmp_path, clock=lambda: 100)
    sent = []
    def handle(request):
        if request.method == "PUT":
            sent.append(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(200, json=dict(device="a", policy=policy("managed"), releases={}))
    def change_during_update(*args):
        if change == "new-heartbeat":
            assert next_report_sequence(tmp_path, clock=lambda: 101) == 101
        elif change == "rebound":
            write_json(device, {"device_id": "b"})
        elif change == "damaged":
            write_json(tmp_path / "report-sequence.json", {"version": 1, "sequence": 100.0})
        else:
            (tmp_path / "report-sequence.json").rename(tmp_path / "previous.json")
        return "updating"
    monkeypatch.setattr(manager, "_listing", change_during_update)
    monkeypatch.setattr(lu, "observe", lambda *a: ("0.3.62", True, "review"))
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        def sync(number):
            return manager.synchronize(tmp_path, "https://example.invalid", {"X-Device-ID":"a"}, number, client)
        assert sync(sequence) is None and not sent
        if change == "new-heartbeat":
            monkeypatch.setattr(manager, "_listing", lambda *a: "review")
            monkeypatch.setattr(lu, "observe", lambda *a: ("0.3.64", True, "review"))
            fresh = sync(next_report_sequence(tmp_path, clock=lambda: 102))
            assert sent == [fresh] and fresh["sequence"] == 102
            assert fresh["listing"] == "0.3.64" and fresh["listing_state"] == "review"


@pytest.mark.parametrize("status", ["busy","review","failed","rolled_back","unverified","pending_exit"])
def test_guard_updates_independently_without_touching_business_apps(tmp_path, monkeypatch, status):
    from siyu_guard import self_update

    assert next_report_sequence(tmp_path, clock=lambda: 7) == 7
    write_json(tmp_path/"report-config.json", {"device_id":"a"})
    record = tmp_path / "watchdog-activity.json"
    record.write_bytes(b"pending results")
    settings = dict(policy("managed"), guard_update=True, clients={release.COLLECTOR: {"mode":"managed"}})
    offer = {"version":"1.2.3","approved":True}
    plan = dict(device="a", policy=settings, releases={GUARD:offer})
    monkeypatch.setattr(manager.sys, "frozen", True, raising=False)
    monkeypatch.setattr(manager,"_selection",lambda *a:None)
    monkeypatch.setattr(manager,"_listing",lambda *a:status)
    monkeypatch.setattr(manager.native_update,"synchronize_clients",lambda *a:{"sourcing":{"state":status}})
    monkeypatch.setattr(manager.collector_update,"synchronize",lambda *a:{"state":status})
    monkeypatch.setattr(manager,"verify_offer",lambda product, value:value)
    monkeypatch.setattr(manager,"_stage",lambda *a:tmp_path/"candidate")
    started = []
    def begin(root, staged, value):
        started.append(value)
        return "updating"
    monkeypatch.setattr(self_update, "begin", begin)
    def handle(req):
        return httpx.Response(204) if req.method == "PUT" else httpx.Response(200,json=plan)
    def check():
        return manager.synchronize(tmp_path,"https://example.invalid",{"X-Device-ID":"a"},7,
                                   httpx.Client(transport=httpx.MockTransport(handle)))
    with manager.InstanceLock(tmp_path, "listing-switch.lock") as locked:
        assert locked and check()["guard_state"] == "waiting"
    assert started == []
    result = check()
    assert result["guard_state"] == "updating" and started == [offer]
    assert result["listing_state"] == result["clients"]["sourcing"]["state"] == status
    assert record.read_bytes() == b"pending results"


def test_native_downloads_have_separate_locks_and_retry_state(tmp_path,monkeypatch):
    from siyu_guard import native_update as native
    import threading
    wait, arrived, release_job = threading.Event(), threading.Event(), threading.Event()
    def fetch(root,product,*args):
        if product == "sourcing":
            wait.set()
            release_job.wait(5)
        else:
            arrived.set()
    monkeypatch.setattr(native, "_fetch", fetch)
    write_json(tmp_path/"report-config.json", {"device_id":"a"})
    def queue(product):
        return native.queue_download(tmp_path,product,{"sha256":"b"*64},"https://example.invalid",{"X-Device-ID":"a"})
    try:
        assert queue("sourcing") == "updating" and wait.wait(4)
        assert queue("sourcing") == "waiting"
        assert queue("workstation") == "updating" and arrived.wait(4)
        assert native.downloading()
    finally:
        release_job.set()
        for job in native._jobs.values():
            assert job.acquire(timeout=5)
            job.release()
    assert not native.downloading()


def test_self_update_switch_and_revert_without_terminating_any_application(tmp_path,monkeypatch):
    from siyu_guard import self_update as su
    current = tmp_path/"manager"
    staged = tmp_path/".update-siyu-watchdog"/"candidate"
    exe = current/EXECUTABLES[GUARD]
    root = tmp_path/"data"
    for path,v in ((current,"0.1.8"),(staged,"0.1.9")):
        path.mkdir(parents=True)
        (path/exe.name).write_text(v)
    old = {"path":str(exe),"offer":{"version":"0.1.8"}}
    job = {"previous":old,"state":"updating","offer":{"version":"0.1.9"},
           "created":su.time.time(),"digest":"a"*64}
    write_json(root/"guard-switch.json",job)
    monkeypatch.setattr(su.sys,"executable",str(staged/exe.name))
    monkeypatch.setattr(su.sys,"frozen",True,raising=False)
    monkeypatch.setattr(su,"__version__","0.1.9")
    monkeypatch.setattr(su,"verify_offer",lambda product,offer:offer)
    monkeypatch.setattr(su,"verified",lambda d,m:(d/exe.name).read_text()==m["version"])
    monkeypatch.setattr(su,"_idle",lambda folder:True)
    monkeypatch.setattr(su,"_wait",lambda check:check())
    monkeypatch.setattr(su,"_healthy",lambda root,exe,since:exe.read_text()=="0.1.8")
    starts=[]
    monkeypatch.setattr(su,"_start",lambda folder,arg:starts.append(((folder/exe.name).read_text(),arg)))
    assert su.apply(root)==1
    assert starts==[("0.1.9","--sentinel"),("0.1.8","--sentinel")]
    assert exe.read_text()=="0.1.8" and not (root/"guard-handoff.json").exists()
    assert json.loads((root/"guard-switch.json").read_bytes())["state"]=="rolled_back"
    assert json.loads((root/"guard-installed.json").read_bytes())==old


# A real signed package, binding, storage and HTTP adapter. Only the Electron
# process boundary is simulated; the launcher records exactly what it was asked to run.
@pytest.fixture
def handover(tmp_path, monkeypatch, bundle):
    from types import SimpleNamespace
    from siyu_guard import listing

    folder, meta, payload, offer = bundle
    data, root = tmp_path / "appdata", tmp_path / "guard"
    old = tmp_path / "active"
    exe = old / EXECUTABLES[LISTING]
    monkeypatch.setattr(lu, "data_folder", lambda: data)
    write_json(root / "config.json", {"items": [dict(id="shop", kind="listing", enabled=True, path=str(exe))]})
    write_json(root / "report-config.json", {"device_id":"d"})
    assert next_report_sequence(root, clock=lambda: 90) == 90
    manager._selection(root, "d", policy("managed"))
    flow = SimpleNamespace(root=root, exe=exe, data=data, staged=folder, meta=meta, calls=[],
                           live=False, mode="pass", downloads=0, choice=policy("managed"))
    activity = data / "watchdog-activity.json"
    flow.activity = activity

    def install(v="0.3.62", **flags):
        app = old / "resources/app"
        write_json(app / "package.json", dict(name="jushuitan-douyin-publisher", version=v, main="dist/main.cjs",
                                               siyuWatchdogDiagnostic=1, **flags))
        exe.write_bytes(b"old")
        assert lu.bind_diagnostic_target(root, "shop", str(exe), v, hashlib.sha256(exe.read_bytes()).hexdigest(),
                                         listing.application_tree_digest(app), listing.application_tree_digest(old))
        info = lu.local_meta(root, "shop", exe)
        flow.old = dict(version=1, processId=71, processStartedAt=123.4, executablePath=str(exe),
                        appVersion=v, executableSha256=info["exeSha256"], appTreeSha256=info["appTreeSha256"],
                        activeCount=0, uncertain=True)
        write_json(activity, flow.old)
    flow.install = install
    install()
    write_json(data / "publisher-job.json", {"status":"finished","tasks":[{"status":"uncertain"}]})
    def handle(request):
        if request.method == "PUT":
            flow.report = json.loads(request.content)
            return httpx.Response(204)
        if request.url.path.endswith(meta["sha256"]):
            flow.downloads += 1
            return httpx.Response(200, content=payload)
        return httpx.Response(200, json=dict(device="d", policy=flow.choice, releases={LISTING:offer}))
    client = httpx.Client(transport=httpx.MockTransport(handle))
    flow.sync = lambda: manager.synchronize(root, "https://example.invalid", {"X-Device-ID":"d"}, 90, client)
    monkeypatch.setattr(listing, "_live", lambda ident: flow.live)
    monkeypatch.setattr(lu, "_live", lambda ident: flow.live)
    monkeypatch.setattr(listing, "_snapshot_matches_live_process", lambda *a: True)
    def presence(_):
        return "running" if flow.live else "absent"
    monkeypatch.setattr(lu, "process_presence", presence)
    monkeypatch.setattr(listing, "process_presence", presence)
    def wait(test, seconds):
        if seconds == 25:
            req = lu._read_snapshot(data / "watchdog-update-request.json")
            flow.calls.append("exit")
            assert req["review"] is True and req["processId"] == 71
            if flow.mode == "refuse":
                return False
            write_json(data / "watchdog-update-exit.json", req)
            flow.live = False
        if seconds == 45:
            commit = lu._read_snapshot(data / "watchdog-update-commit.json")
            assert commit == lu._read_snapshot(data / "watchdog-update-ready.json")
            if flow.mode == "commit-lost":
                return False
            if "review" in commit:
                latch = {k:commit[k] for k in ("version","nonce","appVersion","activitySha256")}
                if flow.mode == "old-latch":
                    latch["appVersion"] = flow.old["appVersion"]
                write_json(data / "watchdog-review-mode.json", latch)
            write_json(activity, {**flow.old, "processId":commit["processId"], "appVersion":meta["version"],
                "executableSha256":meta["exeSha256"], "appTreeSha256":meta["appTreeSha256"],
                "uncertain":bool(commit.get("review")) and flow.mode != "clear"})
        return bool(test())
    monkeypatch.setattr(lu, "_wait", wait)
    def spawn(args, **kwargs):
        check = args[1].startswith("--watchdog-check-update=")
        pid = 101 if check else 102
        flow.calls.append("check" if check else "start")
        assert not flow.live
        assert verified(Path(args[0]).parent, meta)
        response = dict(version=1, processId=pid, nonce=args[1].split("=")[1], appVersion=meta["version"],
                        executablePath=args[0])
        if flow.old["uncertain"]:
            if not check:
                assert args[2:] == ["--watchdog-review"]
            response.update(review=True, activitySha256=hashlib.sha256(activity.read_bytes()).hexdigest())
        else:
            assert len(args) == 2 and not check
        if check:
            if flow.mode == "stale":
                response["nonce"] = "0"*32
            if flow.mode == "changed":
                write_json(activity, {**flow.old, "activeCount":1})
            if flow.mode == "revoked":
                flow.choice = policy("off")
            if flow.mode == "bad-stage":
                (Path(args[0]).parent / "extra.txt").write_text("replaced")
            write_json(data / "watchdog-update-check.json", response)
            return SimpleNamespace(pid=pid, wait=lambda timeout: 1 if flow.mode=="deny" else 0)
        flow.live = True
        if flow.mode == "bad-ready":
            response.pop("review")
        if flow.mode == "startup-change":
            write_json(activity, {**flow.old, "processId":89})
        write_json(data / "watchdog-update-ready.json", response)
        return SimpleNamespace(pid=pid, poll=lambda:None)
    monkeypatch.setattr(lu.subprocess, "Popen", spawn)
    return flow


_REVIEW = pytest.mark.parametrize("bundle", [dict(version="0.3.65", siyuWatchdogReviewUpdate=1)], indirect=True)


@_REVIEW
@pytest.mark.parametrize("legacy", [True, False])
def test_signed_review_handover_keeps_review_and_never_enables_recovery(handover, legacy):
    flow = handover
    flow.live = True
    old_job = flow.data / "publisher-job.json"
    before = old_job.read_bytes()
    if legacy:
        assert flow.sync()["listing_state"] == "review"
        assert flow.downloads == 0 and not flow.calls
        flow.live = False
    else:
        flow.install("0.3.64", siyuWatchdogUpdate=1, siyuWatchdogReviewUpdate=1)
    result = flow.sync()
    assert result["listing_state"] == "review" and result["listing_running"] is True
    assert result["listing"] == "0.3.65" and result == flow.report
    assert flow.calls == ([] if legacy else ["exit"]) + ["check","start"]
    assert not (flow.root / "listing-switch.json").exists()
    assert lu.local_meta(flow.root, "shop", flow.exe)["version"] == "0.3.65"
    assert not lu._checkpoint(flow.data, flow.exe, flow.meta)
    assert flow.sync()["listing_state"] == "review" and flow.downloads == 1
    flow.live = False
    assert lu.listing_presence(str(flow.exe), flow.data)[2] is False
    assert old_job.read_bytes() == before


@_REVIEW
@pytest.mark.parametrize("mode", ["deny","stale","changed","revoked","bad-stage","refuse"])
def test_review_must_be_fresh_and_authorized_before_replacement(handover, mode):
    flow = handover
    flow.mode = mode
    if mode == "refuse":
        flow.live = True
        flow.install("0.3.64", siyuWatchdogUpdate=1, siyuWatchdogReviewUpdate=1)
    assert flow.sync()["listing_state"] in ("waiting","review")
    assert flow.calls == (["exit"] if mode == "refuse" else ["check"])
    assert flow.exe.read_bytes() == b"old"
    assert not (flow.data / "watchdog-update-commit.json").exists()


@_REVIEW
@pytest.mark.parametrize("fields", [{"activeCount":1}, {"activeCount":False}, {"uncertain":1},
                                    {"appTreeSha256":"0"*64}, {"appVersion":"0.3.61"}, {"processId":0}])
def test_busy_or_ambiguous_review_cannot_start_any_program(handover, fields):
    flow = handover
    write_json(flow.activity, {**flow.old, **fields})
    assert flow.sync()["listing_state"] in ("review","unverified")
    assert not flow.calls and not flow.downloads


@_REVIEW
@pytest.mark.parametrize("mode", ["bad-ready","startup-change","commit-lost","clear"])
def test_review_does_not_turn_an_ambiguous_start_into_a_normal_launch(handover, mode):
    flow = handover
    flow.mode = mode
    assert flow.sync()["listing_state"] == "review"
    committed = mode in ("commit-lost", "clear")
    assert (flow.data / "watchdog-update-commit.json").exists() is committed
    assert lu.recover_switch(flow.root) == "review"
    flow.live = False
    assert lu.recover_switch(flow.root) == ("review" if committed else "rolled_back")
    assert flow.calls == ["check","start"]
    assert flow.exe.read_bytes() == (b"sample" if committed else b"old")


@_REVIEW
def test_late_review_latch_requires_new_version_and_does_not_relaunch(handover):
    flow = handover
    flow.mode = "old-latch"
    assert flow.sync()["listing_state"] == "review"
    journal = flow.root / "listing-switch.json"
    assert journal.exists() and lu.recover_switch(flow.root) == "review" and journal.exists()
    latch = flow.data / "watchdog-review-mode.json"
    write_json(latch, {**lu._read_snapshot(latch), "appVersion":flow.meta["version"]})
    assert lu.recover_switch(flow.root) == "review" and not journal.exists()
    assert flow.calls == ["check","start"]


def test_old_package_cannot_consume_review_but_still_supports_ordinary_idle(handover):
    flow = handover
    assert flow.sync()["listing_state"] == "review" and not flow.calls
    assert not (flow.exe.parent.parent / (".update-" + LISTING) / "candidate").exists()
    assert flow.sync()["listing_state"] == "review" and flow.downloads == 1
    flow.old["uncertain"] = False
    write_json(flow.activity, flow.old)
    assert flow.sync()["listing_state"] == "current" and flow.calls == ["start"]
