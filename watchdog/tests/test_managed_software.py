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
from siyu_guard.storage import write_json, guard_config
from siyu_guard.software_release import EXECUTABLES, LISTING, GUARD, verify_offer, verified


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    folder = tmp_path / "source"
    program = folder / EXECUTABLES[LISTING]
    package = folder / "resources/app/package.json"
    package.parent.mkdir(parents=True)
    program.write_bytes(b"sample")
    write_json(package, {"name":"jushuitan-douyin-publisher", "version":"0.3.63", "main":"dist/main.cjs",
                         "siyuWatchdogDiagnostic":1, "siyuWatchdogUpdate":1})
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
    meta = {"schema":1, "version":"0.3.63", "product":LISTING, "algorithm":"RSA3072-SHA256",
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


@pytest.mark.parametrize("status", ["busy","review","failed","rolled_back","unverified","pending_exit"])
def test_guard_updates_independently_without_touching_business_apps(tmp_path, monkeypatch, status):
    from siyu_guard import self_update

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
