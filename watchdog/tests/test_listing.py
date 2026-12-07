import hashlib
import os
from datetime import datetime, timedelta, timezone

import psutil
import pytest

from siyu_guard import guard, listing
from siyu_guard.storage import write_json


@pytest.fixture
def checkpoint(tmp_path):
    app = tmp_path / 'publisher.exe'
    app.write_bytes(b'synthetic executable')
    app_root = tmp_path / 'resources' / 'app'
    write_json(app_root / 'package.json', {'name': 'jushuitan-douyin-publisher', 'version': '0.3.44', 'main': 'dist/main.cjs'})
    (app_root / 'dist').mkdir()
    (app_root / 'dist' / 'main.cjs').write_bytes(b'main')
    (app_root / 'dist' / 'publisher-child.cjs').write_bytes(b'child')
    root = tmp_path / 'app-data'
    identity = {'version': 1, 'processId': 12, 'processStartedAt': 123.0, 'executablePath': str(app)}
    activity = {**identity, 'activeCount': 0, 'uncertain': False, 'appVersion': '0.3.44',
                'executableSha256': hashlib.sha256(app.read_bytes()).hexdigest(),
                'appTreeSha256': listing.application_tree_digest(app_root)}
    write_json(root / 'watchdog-activity.json', activity)
    return app, root, identity, activity


def test_only_a_verified_idle_checkpoint_allows_start(checkpoint, monkeypatch):
    app, root, _, activity = checkpoint
    monkeypatch.setattr(listing, '_live', lambda _: False)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'absent')
    assert listing.listing_presence(str(app), root) == ('absent', '已退出', True)
    for changes in ({'activeCount': 1}, {'uncertain': True}, {'activeCount': None},
                    {'executableSha256': 'a' * 64}, {'appTreeSha256': 'a' * 64},
                    {'appVersion': '0.3.45'}, {'appVersion': 'unknown'}):
        write_json(root / 'watchdog-activity.json', {**activity, **changes})
        assert listing.listing_presence(str(app), root)[2] is False
    write_json(root / 'watchdog-activity.json', activity)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'unknown')
    assert listing.listing_presence(str(app), root)[2] is False
    monkeypatch.setattr(listing, '_live', lambda _: None)
    assert listing.listing_presence(str(app), root)[2] is False


def test_tree_digest_matches_shared_utf8_vector_and_detects_any_program_file_change(tmp_path, checkpoint, monkeypatch):
    tree = tmp_path / 'vector'
    tree.mkdir()
    (tree / 'empty.txt').write_bytes(b'')
    (tree / '中文.txt').write_bytes(b'hello')
    assert listing.application_tree_digest(tree) == 'b7eb359bf64889e61c70f7b043fa7f07979ecbb6735d0194c98b225e5e1195c9'
    app, root, _, _ = checkpoint
    monkeypatch.setattr(listing, '_live', lambda _: False)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'absent')
    assert listing.listing_presence(str(app), root)[2] is True
    (app.parent / 'resources' / 'app' / 'dist' / 'publisher-child.cjs').write_bytes(b'changed')
    assert listing.listing_presence(str(app), root) == ('absent', '版本待核查', False)


def test_running_activity_and_uncertainty_never_launch(checkpoint, monkeypatch):
    app, root, _, activity = checkpoint
    monkeypatch.setattr(listing, '_live', lambda _: True)
    for changes, expected in (({'activeCount': 3}, '工作中'),
                              ({'uncertain': True}, '运行中 · 结果待核查'),
                              ({'activeCount': 3, 'uncertain': True}, '工作中 · 结果待核查'),
                              ({}, '运行中')):
        write_json(root / 'watchdog-activity.json', {**activity, **changes})
        assert listing.listing_presence(str(app), root) == ('running', expected, False)


def test_window_identity_freshness_and_duplicates_are_isolated(checkpoint, monkeypatch):
    app, root, identity, _ = checkpoint
    now = datetime.now(timezone.utc)
    one = {'profileId': 'a' * 32, 'name': '窗口 A', 'status': 'valid', 'observedAt': now.isoformat()}
    two = {'profileId': 'b' * 32, 'name': '窗口 B', 'status': 'expired',
           'observedAt': (now - timedelta(seconds=301)).isoformat()}
    write_json(root / 'watchdog-windows.json', {**identity, 'windows': [one, two, {'profileId': 'bad'}, one]})
    monkeypatch.setattr(listing, '_live', lambda _: True)
    rows = listing.listing_windows(str(app), root, 'listing', now=now)
    assert len(rows) == 2
    assert [row['state'] for row in rows] == ['unknown', 'unknown']
    write_json(root / 'watchdog-windows.json', {**identity, 'windows': [one, {**two, 'observedAt': now.isoformat()}]})
    rows = listing.listing_windows(str(app), root, 'listing', now=now)
    assert [row['state'] for row in rows] == ['valid', 'expired']
    assert rows[0]['id'] != rows[1]['id']
    assert all('profileId' not in row and 'executablePath' not in row for row in rows)
    assert listing.listing_windows(str(app), root, 'other', now=now)[0]['id'] != rows[0]['id']
    monkeypatch.setattr(listing, '_live', lambda _: False)
    assert all(row['state'] == 'unknown' for row in listing.listing_windows(str(app), root, 'listing', now=now))


def test_missing_corrupt_or_different_process_snapshot_never_proves_idle(checkpoint):
    app, root, _, activity = checkpoint
    write_json(root / 'watchdog-activity.json', {**activity, 'executablePath': str(app.parent / 'other.exe')})
    assert listing.listing_presence(str(app), root)[2] is False
    (root / 'watchdog-activity.json').write_text('{', encoding='utf-8')
    assert listing.listing_presence(str(app), root)[2] is False


def test_process_identity_uses_actual_windows_process_creation_time():
    process = psutil.Process(os.getpid())
    identity = (process.pid, process.create_time(), process.exe())
    assert listing._live(identity) is True
    assert listing._live((process.pid, process.create_time() - 30, process.exe())) is False


def test_restart_waits_and_rechecks_after_race(tmp_path, monkeypatch):
    clock, launched = [0], []
    monkeypatch.setenv('APPDATA', str(tmp_path))
    states = iter([('absent', '已退出', True), ('absent', '已退出', True), ('running', '工作中', False)])
    monkeypatch.setattr(guard, 'listing_presence', lambda *_: next(states))
    monitor = guard.Guard(tmp_path, clock=lambda: clock[0], launcher=lambda *a, **k: launched.append(a))
    item = {'id': 'listing', 'kind': 'listing', 'path': 'app.exe', 'restart': True}
    assert monitor.check(item) == '等待恢复'
    clock[0] = 30
    assert monitor.check(item) == '状态未确认'
    assert not launched


def test_two_devices_can_emit_independent_windows_and_malformed_does_not_break_other_software(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    write_json(tmp_path / 'config.json', {'items': [
        {'id': 'listing', 'name': '上架', 'kind': 'listing', 'path': 'app.exe', 'enabled': True},
        {'id': 'bit', 'name': '比特', 'kind': 'bit', 'path': 'bit.exe', 'enabled': True},
    ]})
    monkeypatch.setattr(guard, 'listing_presence', lambda *_: ('unknown', '任务状态未确认', False))
    monkeypatch.setattr(guard, 'process_presence', lambda *_: 'running')
    monkeypatch.setattr(guard, 'bit_api', lambda: '接口正常')
    rows = guard.Guard(tmp_path).poll()
    assert [(item['id'], item['state']) for item in rows] == [('listing', '任务状态未确认'), ('bit', '运行中 · 接口正常')]


def test_large_window_snapshot_is_bounded_and_does_not_block_other_software(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    write_json(tmp_path / 'config.json', {'items': [
        {'id': 'listing', 'name': '上架', 'kind': 'listing', 'path': 'app.exe', 'enabled': True},
        {'id': 'bit', 'name': '比特', 'kind': 'bit', 'path': 'bit.exe', 'enabled': True},
    ]})
    monkeypatch.setattr(guard, 'listing_presence', lambda *_: ('unknown', '任务状态未确认', False))
    monkeypatch.setattr(guard, 'process_presence', lambda *_: 'running')
    monkeypatch.setattr(guard, 'bit_api', lambda: '接口正常')
    monkeypatch.setattr(guard, 'listing_windows', lambda *_: [
        {'id': f'window-{i}', 'name': f'窗口 {i}', 'kind': 'listing_window', 'state': 'unknown'}
        for i in range(1200)])
    rows = guard.Guard(tmp_path).poll()
    assert len(rows) == 1000 and rows[1]['id'] == 'bit' and rows[-1]['state'] == 'unknown'
    assert rows[-1]['name'] == '其余监测项目'


def test_large_program_configuration_remains_compatible_with_old_storage_limit(tmp_path, monkeypatch):
    items = [{'id': f'p-{i}', 'name': f'程序 {i}', 'kind': 'process', 'path': f'app-{i}.exe', 'enabled': False}
             for i in range(150)]
    write_json(tmp_path / 'config.json', {'items': items})
    rows = guard.Guard(tmp_path).poll()
    assert len(rows) == 100 and rows[-1]['name'] == '其余监测项目'
    assert rows[-1]['kind'] == 'process' and rows[-1]['state'] == '状态未确认'
