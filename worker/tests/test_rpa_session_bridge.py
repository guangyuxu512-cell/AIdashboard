import asyncio
import json
import itertools
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from app.rpa_session_bridge import (
    BridgeDiscovery, RpaAutoBridge, RpaBridgeError, RpaLocalBridge, TrustedRpaInstallation,
    _stored_session_identity, _stored_session_revisions, discover_rpa, helper_tree_digest,
)


def fixture_installation(tmp_path: Path):
    root = tmp_path / "trusted-rpa"
    helper_dir = root / "resources" / "listing-worker"
    helper_dir.mkdir(parents=True)
    (helper_dir / "listing-worker.exe").write_bytes(b"synthetic exe")
    (root / "店群自动化软件.exe").write_bytes(b"synthetic RPA")
    (helper_dir / "_internal").mkdir()
    (helper_dir / "_internal" / "dependency.dll").write_bytes(b"synthetic dependency")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "shop-manager.db").write_bytes(b"synthetic database")
    installation_id = uuid4()
    discovery = BridgeDiscovery(contractVersion=1, installationId=installation_id,
        appVersion="test", helperPath=str(helper_dir / "listing-worker.exe"),
        databasePath=str(data_dir / "shop-manager.db"))
    (data_dir / "worker-session-bridge.json").write_text(
        discovery.model_dump_json(by_alias=True), encoding="utf-8")
    trust = TrustedRpaInstallation(root, helper_tree_digest(helper_dir))
    return root, data_dir, trust, discovery


def test_product_action_uses_trusted_one_shot_entry_and_never_retries_a_lost_receipt(tmp_path, monkeypatch):
    _, data_dir, trust, info = fixture_installation(tmp_path)
    original = asyncio.create_subprocess_exec
    calls = []
    program = """
import json, sys
assert json.loads(sys.stdin.readline())['type'] == 'init'
print(json.dumps({'ok': True, 'result': {'contractVersion': 1, 'installationId': sys.argv[1]}}), flush=True)
assert json.loads(sys.stdin.readline())['type'] == 'merchant_product_action'
"""

    async def spawn(path, mode, **kwargs):
        assert str(path) == str(info.helper_path)
        assert mode == '--worker-product-stdio'
        calls.append(mode)
        return await original(sys.executable, '-c', program, str(info.installation_id), **kwargs)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    bridge = RpaAutoBridge(data_dir, lambda: {trust.helper_tree_sha256})
    with pytest.raises(RpaBridgeError, match='RPA_BRIDGE_COMMAND_(EXITED|EOF)'):
        asyncio.run(bridge.merchant_product_action({'type':'merchant_product_action'}))
    assert calls == ['--worker-product-stdio']


def test_session_revision_changes_when_rpa_saves_a_new_snapshot(tmp_path):
    database = tmp_path / "shop-manager.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE worker_shop_sessions (local_shop_id TEXT, platform_shop_id TEXT, "
                           "captured_at TEXT, encrypted_payload TEXT)")
        connection.execute("INSERT INTO worker_shop_sessions VALUES (?, ?, ?, ?)",
                           ("local-1", "shop-1", "time-a", "synthetic-encrypted-a"))
    first = _stored_session_revisions(str(database))
    assert len(first[("local-1", "shop-1")]) == 64
    assert "synthetic-encrypted-a" not in repr(first)
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE worker_shop_sessions SET encrypted_payload=?", ("synthetic-encrypted-b",))
    second = _stored_session_revisions(str(database))
    assert first[("local-1", "shop-1")] != second[("local-1", "shop-1")]
    assert _stored_session_revisions(str(tmp_path / "missing.db")) is None
    legacy = tmp_path / "legacy.db"
    with sqlite3.connect(legacy) as connection:
        connection.execute("CREATE TABLE other_table (id INTEGER)")
    assert _stored_session_revisions(str(legacy)) == {}


def test_locked_sqlite_is_unavailable_instead_of_empty(tmp_path):
    database = tmp_path / 'locked.db'
    connection = sqlite3.connect(database)
    try:
        connection.execute('CREATE TABLE worker_shop_sessions (local_shop_id TEXT, platform_shop_id TEXT, '
                           'captured_at TEXT, encrypted_payload TEXT)')
        connection.commit()
        connection.execute('BEGIN EXCLUSIVE')
        assert _stored_session_revisions(str(database)) is None
    finally:
        connection.rollback()
        connection.close()
    assert _stored_session_revisions(str(database)) == {}


def test_session_identity_binds_saved_snapshot_to_current_installation_and_shop(tmp_path):
    database = tmp_path / 'shop-manager.db'
    installation = str(uuid4())
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE app_settings (key TEXT,value TEXT)')
        connection.execute('INSERT INTO app_settings VALUES (?,?)', ('observability.installation_id', installation))
        connection.execute('CREATE TABLE shops (local_shop_id TEXT,platform TEXT,platform_shop_id TEXT,archived_at TEXT)')
        connection.execute('INSERT INTO shops VALUES (?,?,?,NULL)', ('local-1', 'douyin', 'shop-1'))
        connection.execute('CREATE TABLE worker_shop_sessions (local_shop_id TEXT,platform_shop_id TEXT,captured_at TEXT,encrypted_payload TEXT)')
        connection.execute('INSERT INTO worker_shop_sessions VALUES (?,?,?,?)', ('local-1', 'shop-1', 'time', 'synthetic-encrypted'))
    identity = _stored_session_identity(str(database), 'local-1', 'shop-1')
    assert identity[0] == installation
    assert len(identity[1]) == 64
    assert 'synthetic-encrypted' not in repr(identity)
    assert _stored_session_identity(str(database), 'local-1', 'wrong-shop') is None
    with sqlite3.connect(database) as connection:
        connection.execute('UPDATE shops SET archived_at=?', ('today',))
    assert _stored_session_identity(str(database), 'local-1', 'shop-1') is None


def test_refresh_launch_requires_the_expected_rpa_installation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    installation = uuid4()
    calls = []
    class LocalBridge:
        discovery = SimpleNamespace(installation_id=installation)
        async def request_session_refresh(self, *args):
            calls.append(args)
            return True
    bridge = RpaAutoBridge(tmp_path, lambda: frozenset())
    monkeypatch.setattr(bridge, '_bridge', lambda: LocalBridge())
    with pytest.raises(RpaBridgeError, match='RPA_IDENTITY_MISMATCH'):
        asyncio.run(bridge.request_session_refresh('a', '1', 'a' * 64, False,
                                                   expected_installation_id=str(uuid4())))
    assert calls == []
    assert asyncio.run(bridge.request_session_refresh('a', '1', 'a' * 64, False,
                                                      expected_installation_id=str(installation)))
    assert len(calls) == 1


def test_discovery_rejects_tampered_helper_dependency(tmp_path):
    root, data_dir, trust, discovery = fixture_installation(tmp_path)
    assert discover_rpa(data_dir, trust) == discovery
    (root / "resources/listing-worker/_internal/dependency.dll").write_bytes(b"tampered")
    with pytest.raises(RpaBridgeError, match="RPA_HELPER_UNTRUSTED"):
        discover_rpa(data_dir, trust)


def test_marker_cannot_choose_another_executable(tmp_path):
    root, data_dir, trust, discovery = fixture_installation(tmp_path)
    other = tmp_path / "malicious/resources/listing-worker"
    other.mkdir(parents=True)
    (other / "listing-worker.exe").write_bytes(b"synthetic exe")
    tampered = discovery.model_copy(update={"helper_path": str(other / "listing-worker.exe")})
    (data_dir / "worker-session-bridge.json").write_text(tampered.model_dump_json(by_alias=True), encoding="utf-8")
    with pytest.raises(RpaBridgeError, match="RPA_HELPER_UNTRUSTED"):
        discover_rpa(data_dir, trust)


def test_automatic_discovery_requires_signed_release_digest(tmp_path):
    _, data_dir, trust, _ = fixture_installation(tmp_path)
    with pytest.raises(RpaBridgeError, match="RPA_HELPER_UNTRUSTED"):
        RpaAutoBridge(data_dir, lambda: frozenset())._bridge()
    bridge = RpaAutoBridge(data_dir, lambda: frozenset({trust.helper_tree_sha256}))._bridge()
    assert bridge.discovery.installation_id


def test_cached_discovery_keeps_allowlist_and_checks_tree_before_launch(tmp_path, monkeypatch):
    root, data_dir, trust, _ = fixture_installation(tmp_path)
    import app.rpa_session_bridge as module
    original_digest = module.helper_tree_digest
    hashes = []

    def digest(path):
        hashes.append(1)
        return original_digest(path)

    monkeypatch.setattr(module, 'helper_tree_digest', digest)
    allowed = {trust.helper_tree_sha256}
    auto = RpaAutoBridge(data_dir, lambda: frozenset(allowed))
    assert auto._bridge() is auto._bridge()
    assert len(hashes) == 2  # Discovery hashes twice only on the first use.
    allowed.clear()
    with pytest.raises(RpaBridgeError, match="RPA_HELPER_UNTRUSTED"):
        auto._bridge()
    allowed.add(trust.helper_tree_sha256)
    (root / "resources/listing-worker/_internal/dependency.dll").write_bytes(b"tampered")

    async def never_launch(*args, **kwargs):
        raise AssertionError("changed helper must never launch")

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', never_launch)
    with pytest.raises(RpaBridgeError, match="RPA_HELPER_UNTRUSTED"):
        asyncio.run(auto.list_shops())


@pytest.mark.parametrize("supports_compass", [True, False])
def test_identity_checked_and_session_remains_in_memory(tmp_path, monkeypatch, supports_compass):
    _, data_dir, trust, info = fixture_installation(tmp_path)
    database = Path(info.database_path)
    database.unlink()
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE worker_shop_sessions (local_shop_id TEXT, platform_shop_id TEXT, captured_at TEXT, encrypted_payload TEXT)")
        connection.execute("INSERT INTO worker_shop_sessions VALUES (?, ?, ?, ?)",
                           ("a", "1", "time-a", "synthetic-encrypted-a"))
    script = tmp_path / "fake_helper.py"
    script.write_text('''import json,sys\n'
'iid=sys.argv[1]\n'
'for line in sys.stdin:\n'
' d=json.loads(line)\n'
' if d["type"] == "init": r={"contractVersion":1,"installationId":iid}\n'
' elif d["type"] == "list_stored_shops": r={"installationId":iid,"shops":[{"localShopId":"a","platformShopId":"1","shopName":"demo","platform":"douyin","sessionStored":True}]}\n'
' elif d["type"] == "compass_status":\n'
'  if sys.argv[2] == "False": print(json.dumps({"ok":False,"errorCode":"INVALID_REQUEST"}),flush=True); continue\n'
'  r={"verified":True}\n'
' elif d["type"] == "read_stored_session": r={"localShopId":"a","platformShopId":"1","platform":"douyin","userAgent":"test","cookies":[{"name":"example","value":"synthetic-secret","domain":".jinritemai.com","path":"/"},{"name":"compass","value":"synthetic-compass","domain":"compass.jinritemai.com","path":"/"}]}\n'
' elif d["type"] == "request_session_refresh":\n'
'  assert d["localShopId"] == "a" and d["expectedPlatformShopId"] == "1" and d["sessionRevision"] == "a" * 64 and d["requireCompass"] is True\n'
'  r={"requested":True}\n'
' elif d["type"] == "session_refresh_status": r={"outcome":"manual_required","observedAt":"2026-11-23T00:00:00.000Z"}\n'
' else: raise ValueError("unexpected legacy browser command")\n'
' print(json.dumps({"ok":True,"result":r}),flush=True)\n'''.replace("'\n'", ""), encoding="utf-8")
    original = asyncio.create_subprocess_exec

    async def fake_spawn(*args, **kwargs):
        from app.shared.subprocesses import windows_no_window_creation_flags
        assert args[0].endswith("listing-worker.exe")
        assert args[1] == "--worker-session-stdio"
        assert kwargs.get("creationflags") == windows_no_window_creation_flags()
        return await original(sys.executable, str(script), str(info.installation_id), str(supports_compass), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    bridge = RpaLocalBridge(info, data_dir, trust)
    inventory = asyncio.run(bridge.list_shops())
    assert inventory.shops[0].local_shop_id == "a"
    assert inventory.shops[0].session_stored is True
    assert inventory.shops[0].rpa_helper_digest == trust.helper_tree_sha256
    assert "rpa_helper_digest" not in inventory.shops[0].model_dump()
    assert inventory.shops[0].compass_session_verified is (True if supports_compass else None)
    assert len(inventory.shops[0].session_revision) == 64
    assert "synthetic-encrypted-a" not in inventory.model_dump_json()
    import app.rpa_session_bridge as module
    original_digest = module.helper_tree_digest
    hashes = []
    def count_digest(path):
        hashes.append(1)
        return original_digest(path)
    with monkeypatch.context() as context:
        context.setattr(module, 'helper_tree_digest', count_digest)
        automatic = RpaAutoBridge(data_dir, lambda: frozenset({trust.helper_tree_sha256}))
        assert asyncio.run(automatic.list_shops()).shops[0].session_stored
        assert asyncio.run(automatic.list_shops()).shops[0].session_stored
        assert len(hashes) == 4  # First discovery + check, then one check per launch.
    if supports_compass:
        first = {('a', '1'): 'a' * 64}
        second = {('a', '1'): 'b' * 64}
        snapshots = iter([first, second, second, second])
        monkeypatch.setattr('app.rpa_session_bridge._stored_session_revisions', lambda _path: next(snapshots))
        changed = asyncio.run(bridge.list_shops())
        assert changed.shops[0].session_revision == 'b' * 64
        assert changed.shops[0].compass_session_verified is True
        snapshots = itertools.cycle([first, second])
        with pytest.raises(RpaBridgeError, match="RPA_INVENTORY_UNAVAILABLE"):
            asyncio.run(bridge.list_shops())
        monkeypatch.setattr('app.rpa_session_bridge._stored_session_revisions', lambda _path: None)
        with pytest.raises(RpaBridgeError, match="RPA_INVENTORY_UNAVAILABLE"):
            asyncio.run(bridge.list_shops())
        from app.rpa_session_bridge import _BridgeProcess
        original_call = _BridgeProcess.call
        async def mismatched_identity(self, data):
            if data.get('type') == 'compass_status':
                raise RpaBridgeError('RPA_SHOP_IDENTITY_MISMATCH')
            return await original_call(self, data)
        with monkeypatch.context() as context:
            context.setattr('app.rpa_session_bridge._stored_session_revisions', lambda _path: first)
            context.setattr(_BridgeProcess, 'call', mismatched_identity)
            with pytest.raises(RpaBridgeError, match="RPA_INVENTORY_UNAVAILABLE"):
                asyncio.run(bridge.list_shops())
        calls = [0]
        async def changed_mapping(self, data):
            value = await original_call(self, data)
            if data.get('type') == 'list_stored_shops':
                calls[0] += 1
                if calls[0] % 2 == 0:
                    value['shops'][0]['platformShopId'] = 'different'
            return value
        with monkeypatch.context() as context:
            context.setattr('app.rpa_session_bridge._stored_session_revisions', lambda _path: first)
            context.setattr(_BridgeProcess, 'call', changed_mapping)
            with pytest.raises(RpaBridgeError, match="RPA_INVENTORY_UNAVAILABLE"):
                asyncio.run(bridge.list_shops())
        current = [first]
        calls = [0]
        async def snapshot_saved_during_final_list(self, data):
            value = await original_call(self, data)
            if data.get('type') == 'list_stored_shops':
                calls[0] += 1
                if calls[0] == 2:
                    current[0] = second
            return value
        with monkeypatch.context() as context:
            context.setattr('app.rpa_session_bridge._stored_session_revisions', lambda _path: current[0])
            context.setattr(_BridgeProcess, 'call', snapshot_saved_during_final_list)
            assert asyncio.run(bridge.list_shops()).shops[0].session_revision == 'b' * 64
    session = asyncio.run(bridge.read_session("a", "1"))
    assert asyncio.run(bridge.request_session_refresh("a", "1", "a" * 64, True)) is True
    status = asyncio.run(bridge.session_refresh_status("a", "1", "a" * 64))
    assert status is not None and status.outcome == "manual_required"
    assert session.cookies[0].value.get_secret_value() == "synthetic-secret"
    assert session.cookies[1].domain == "compass.jinritemai.com"
    assert "synthetic-secret" not in repr(session)
    with pytest.raises(RpaBridgeError, match="RPA_SHOP_IDENTITY_MISMATCH"):
        asyncio.run(bridge.read_session("b", "1"))
