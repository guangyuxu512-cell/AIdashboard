import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from datetime import datetime, timezone

import psutil
import pytest

from siyu_guard import guard, listing, listing_diagnostic as diagnostic
from siyu_guard.storage import write_json


def release(tmp_path):
    app = tmp_path / 'release' / 'publisher.exe'
    app.parent.mkdir()
    app.write_bytes(b'verified publisher')
    tree = app.parent / 'resources' / 'app'
    write_json(tree / 'package.json', {'name': 'jushuitan-douyin-publisher', 'version': '0.3.47',
                                      'main': 'dist/main.cjs', 'siyuWatchdogDiagnostic': 1})
    (tree / 'dist').mkdir()
    (tree / 'dist' / 'main.cjs').write_bytes(b'diagnostic program')
    target = {'mode': diagnostic.DIAGNOSTIC_MODE, 'executablePath': str(app), 'appVersion': '0.3.47',
              'executableSha256': hashlib.sha256(app.read_bytes()).hexdigest(),
              'appTreeSha256': listing.application_tree_digest(tree),
              'installationTreeSha256': listing.application_tree_digest(app.parent)}
    return app, tree, target


def activity(app, *, old_path=None):
    return {'version': 1, 'processId': 101, 'processStartedAt': 100.0,
            'executablePath': str(old_path or app), 'activeCount': 1, 'uncertain': True,
            'appVersion': '0.3.46', 'executableSha256': 'a' * 64, 'appTreeSha256': 'b' * 64}


def configure(root, app, target):
    write_json(root / 'config.json', {'items': [{'id': 'listing-1', 'kind': 'listing',
               'path': str(app), 'enabled': True, 'restart': True}]})
    write_json(root / 'listing-diagnostic-targets.json', {'version': 1, 'targets': {'listing-1': target}})


def test_binding_requires_explicit_release_identity_and_capability(tmp_path):
    app, tree, target = release(tmp_path)
    root = tmp_path / 'guard'
    write_json(root / 'config.json', {'items': [{'id': 'listing-1', 'kind': 'listing',
               'path': str(app), 'enabled': True, 'restart': True}]})
    args = (root, 'listing-1', str(app), target['appVersion'], target['executableSha256'],
            target['appTreeSha256'], target['installationTreeSha256'])
    assert not diagnostic.bind_diagnostic_target(*args[:-1], '0' * 64)
    assert not (root / 'listing-diagnostic-targets.json').exists()
    assert diagnostic.bind_diagnostic_target(*args)
    assert diagnostic.diagnostic_target(root, 'listing-1', str(app)) == target
    assert diagnostic.diagnostic_target(root, 'other', str(app)) is None
    package = tree / 'package.json'
    write_json(package, {'name': 'jushuitan-douyin-publisher', 'version': '0.3.47', 'main': 'dist/main.cjs'})
    changed_tree = listing.application_tree_digest(tree)
    assert not diagnostic.bind_diagnostic_target(*args[:-2], changed_tree, listing.application_tree_digest(app.parent))
    assert diagnostic.diagnostic_target(root, 'listing-1', str(app)) == target


def test_binding_preserves_corrupt_existing_authority(tmp_path):
    app, _, target = release(tmp_path)
    root = tmp_path / 'guard'
    write_json(root / 'config.json', {'items': [{'id': 'listing-1', 'kind': 'listing',
               'path': str(app), 'enabled': True, 'restart': True}]})
    authority = root / 'listing-diagnostic-targets.json'
    authority.write_bytes(b'{corrupt')
    assert not diagnostic.bind_diagnostic_target(root, 'listing-1', str(app), target['appVersion'],
                                                 target['executableSha256'], target['appTreeSha256'],
                                                 target['installationTreeSha256'])
    assert authority.read_bytes() == b'{corrupt'


def test_launcher_supplies_only_the_fixed_diagnostic_argument(tmp_path, monkeypatch):
    app, _, _ = release(tmp_path)
    calls = []
    monkeypatch.setattr(guard.subprocess, 'Popen', lambda *args, **kwargs: calls.append((args, kwargs)))
    guard.start_program(str(app), diagnostic=True)
    assert calls[0][0][0] == [str(app), '--watchdog-diagnostic']
    assert calls[0][1]['cwd'] == str(app.parent)


def test_uncertain_checkpoint_may_only_start_verified_diagnostic(tmp_path, monkeypatch):
    app, tree, target = release(tmp_path)
    root = tmp_path / 'data'
    old = activity(app)
    write_json(root / 'watchdog-activity.json', old)
    before = (root / 'watchdog-activity.json').read_bytes()
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    assert diagnostic.diagnostic_presence(str(app), root, target) == ('absent', '任务状态待核查', True)
    assert (root / 'watchdog-activity.json').read_bytes() == before
    (tree / 'dist' / 'main.cjs').write_bytes(b'tampered')
    assert diagnostic.diagnostic_presence(str(app), root, target) == ('unknown', '版本待核查', False)
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'unknown')
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]
    monkeypatch.setattr(diagnostic, '_live', lambda _: True)
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]


def test_runtime_file_change_blocks_even_when_exe_and_app_tree_match(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    root = tmp_path / 'data'
    write_json(root / 'watchdog-activity.json', activity(app))
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    assert diagnostic.diagnostic_presence(str(app), root, target)[2]
    (app.parent / 'resources.pak').write_bytes(b'unverified runtime')
    assert diagnostic.diagnostic_presence(str(app), root, target) == ('unknown', '版本待核查', False)


def test_old_process_path_and_malformed_markers_are_not_trusted(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    root = tmp_path / 'data'
    old = tmp_path / 'old' / app.name
    write_json(root / 'watchdog-activity.json', activity(app, old_path=old))
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    assert diagnostic.diagnostic_presence(str(app), root, target)[2]
    write_json(root / 'watchdog-diagnostic.json', {'version': 1, 'mode': 'diagnostic'})
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]
    write_json(root / 'watchdog-activity.json', activity(app, old_path=old.with_name('different.exe')))
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]


def test_exited_prior_diagnostic_marker_allows_verified_new_release(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    root = tmp_path / 'data'
    old_path = tmp_path / 'previous-release' / app.name
    write_json(root / 'watchdog-activity.json', activity(app, old_path=old_path))
    prior = {'version': 1, 'mode': 'diagnostic', 'processId': 202, 'processStartedAt': 200.0,
             'executablePath': str(old_path), 'appVersion': '0.3.46',
             'executableSha256': 'c' * 64, 'appTreeSha256': 'd' * 64}
    write_json(root / 'watchdog-diagnostic.json', prior)
    before = (root / 'watchdog-diagnostic.json').read_bytes()
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: False)
    assert diagnostic.diagnostic_presence(str(app), root, target) == ('absent', '任务状态待核查', True)
    assert (root / 'watchdog-diagnostic.json').read_bytes() == before
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: True)
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: None)
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]
    write_json(root / 'watchdog-diagnostic.json', {**prior, 'appTreeSha256': 'invalid'})
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: False)
    assert not diagnostic.diagnostic_presence(str(app), root, target)[2]


def test_diagnostic_keeps_prior_window_names_but_never_old_valid_state(tmp_path):
    app, _, _ = release(tmp_path)
    root = tmp_path / 'data'
    old = tmp_path / 'old' / app.name
    prior = activity(app, old_path=old)
    write_json(root / 'watchdog-activity.json', prior)
    snapshot = {key: prior[key] for key in ('version', 'processId', 'processStartedAt', 'executablePath')}
    snapshot['windows'] = [{'profileId': 'a' * 32, 'name': '窗口 A', 'status': 'valid',
                            'observedAt': datetime.now(timezone.utc).isoformat()}]
    write_json(root / 'watchdog-windows.json', snapshot)
    assert listing.listing_windows(str(app), root, 'listing-1') == []
    rows = listing.listing_windows(str(app), root, 'listing-1', allow_historical=True)
    assert len(rows) == 1 and rows[0]['name'] == '窗口 A' and rows[0]['state'] == 'unknown'
    snapshot['processId'] = 777
    write_json(root / 'watchdog-windows.json', snapshot)
    assert listing.listing_windows(str(app), root, 'listing-1', allow_historical=True) == []


def test_diagnostic_marker_requires_matching_live_mode(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    root = tmp_path / 'data'
    write_json(root / 'watchdog-activity.json', activity(app))
    marker = {'version': 1, 'mode': 'diagnostic', 'processId': 202, 'processStartedAt': 200.0,
              **{key: target[key] for key in ('executablePath', 'appVersion', 'executableSha256', 'appTreeSha256')}}
    write_json(root / 'watchdog-diagnostic.json', marker)
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: True)
    assert diagnostic.diagnostic_presence(str(app), root, target) == ('running', '诊断运行中 · 待核查', False)
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: None)
    assert diagnostic.diagnostic_presence(str(app), root, target) == ('unknown', '诊断状态未确认', False)


def test_running_diagnostic_release_is_verified_once_per_actual_process(tmp_path, monkeypatch):
    app, tree, target = release(tmp_path)
    root, data = tmp_path / 'guard', tmp_path / 'roaming' / 'jushuitan-douyin-publisher'
    configure(root, app, target)
    write_json(data / 'watchdog-activity.json', activity(app))
    marker = {'version': 1, 'mode': 'diagnostic', 'processId': 202, 'processStartedAt': 200.0,
              **{key: target[key] for key in ('executablePath', 'appVersion', 'executableSha256', 'appTreeSha256')}}
    write_json(data / 'watchdog-diagnostic.json', marker)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(listing, '_live', lambda _: False)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'running')
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: True)
    verified, calls = diagnostic.verified_listing_installation, []
    def verify(*args, **kwargs):
        calls.append(True)
        return verified(*args, **kwargs)
    monkeypatch.setattr(diagnostic, 'verified_listing_installation', verify)
    monitor = guard.Guard(root)
    item = {'id': 'listing-1', 'kind': 'listing', 'path': str(app), 'restart': True}
    assert monitor.check(item) == '诊断运行中 · 待核查'
    assert monitor.check(item) == '诊断运行中 · 待核查'
    assert len(calls) == 1
    (tree / 'dist' / 'main.cjs').write_bytes(b'tampered')
    write_json(data / 'watchdog-diagnostic.json', {**marker, 'processId': 203, 'processStartedAt': 201.0})
    assert monitor.check(item) == '诊断状态未确认'
    assert len(calls) == 2


def test_guard_reports_diagnostic_as_uncertain_and_prior_windows_as_unknown(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    root, data = tmp_path / 'guard', tmp_path / 'roaming' / 'jushuitan-douyin-publisher'
    configure(root, app, target)
    old = activity(app, old_path=tmp_path / 'old' / app.name)
    write_json(data / 'watchdog-activity.json', old)
    write_json(data / 'watchdog-windows.json', {
        **{key: old[key] for key in ('version', 'processId', 'processStartedAt', 'executablePath')},
        'windows': [{'profileId': 'a' * 32, 'name': '窗口 A', 'status': 'valid',
                     'observedAt': datetime.now(timezone.utc).isoformat()}]})
    write_json(data / 'watchdog-diagnostic.json', {
        'version': 1, 'mode': 'diagnostic', 'processId': 202, 'processStartedAt': 200.0,
        **{key: target[key] for key in ('executablePath', 'appVersion', 'executableSha256', 'appTreeSha256')}})
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, '_diagnostic_live', lambda _: True)
    rows = guard.Guard(root).poll()
    assert rows[0]['state'] == '诊断运行中 · 待核查'
    assert rows[1]['name'] == '窗口 A' and rows[1]['state'] == 'unknown'
    from siyu_guard.reporting import health_code
    assert health_code(rows[0]['state']) == 'uncertain'


def test_mode_checks_actual_process_arguments(monkeypatch):
    process = psutil.Process(os.getpid())
    identity = (process.pid, process.create_time(), process.exe())
    assert diagnostic._diagnostic_live(identity) is None
    class Fake:
        def exe(self): return identity[2]
        def create_time(self): return identity[1]
        def cmdline(self): return [identity[2], '--watchdog-diagnostic']
    monkeypatch.setattr(diagnostic.psutil, 'Process', lambda _: Fake())
    assert diagnostic._diagnostic_live(identity) is True
    Fake.cmdline = lambda _: [identity[2], '--watchdog-diagnostic', '--type=renderer']
    assert diagnostic._diagnostic_live(identity) is None


def test_guard_grace_rechecks_and_only_launches_diagnostic(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    data = tmp_path / 'roaming' / 'jushuitan-douyin-publisher'
    root = tmp_path / 'guard'
    configure(root, app, target)
    write_json(data / 'watchdog-activity.json', activity(app))
    before = (data / 'watchdog-activity.json').read_bytes()
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(listing, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'absent')
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    now, calls = [0], []
    monitor = guard.Guard(root, clock=lambda: now[0], launcher=lambda *a, **k: calls.append((a, k)))
    item = {'id': 'listing-1', 'kind': 'listing', 'path': str(app), 'restart': True}
    assert monitor.check(item) == '等待恢复'
    now[0] = 30
    assert monitor.check(item) == '启动中'
    assert calls == [((str(app),), {'diagnostic': True})]
    assert (data / 'watchdog-activity.json').read_bytes() == before
    assert monitor.check(item) == '等待重试'


def test_guard_does_not_start_when_trust_changes_or_restart_disabled(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    data = tmp_path / 'roaming' / 'jushuitan-douyin-publisher'
    root = tmp_path / 'guard'
    configure(root, app, target)
    write_json(data / 'watchdog-activity.json', activity(app))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(listing, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'absent')
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    now, calls = [0], []
    monitor = guard.Guard(root, clock=lambda: now[0], launcher=lambda *a, **k: calls.append((a, k)))
    item = {'id': 'listing-1', 'kind': 'listing', 'path': str(app), 'restart': False}
    assert monitor.check(item) == '未运行'
    item['restart'] = True
    assert monitor.check(item) == '等待恢复'
    now[0] = 30
    write_json(root / 'listing-diagnostic-targets.json', {'version': 1, 'targets': {}})
    assert not monitor.check(item) == '启动中'
    assert not calls


def test_config_change_during_wait_prevents_diagnostic_start(tmp_path, monkeypatch):
    app, _, target = release(tmp_path)
    data = tmp_path / 'roaming' / 'jushuitan-douyin-publisher'
    root = tmp_path / 'guard'
    configure(root, app, target)
    write_json(data / 'watchdog-activity.json', activity(app))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(listing, '_live', lambda _: False)
    monkeypatch.setattr(diagnostic, '_live', lambda _: False)
    monkeypatch.setattr(listing, 'process_presence', lambda _: 'absent')
    monkeypatch.setattr(diagnostic, 'process_presence', lambda _: 'absent')
    now, calls = [0], []
    monitor = guard.Guard(root, clock=lambda: now[0], launcher=lambda *a, **k: calls.append((a, k)))
    item = {'id': 'listing-1', 'kind': 'listing', 'path': str(app), 'restart': True}
    assert monitor.check(item) == '等待恢复'
    now[0] = 30
    write_json(root / 'config.json', {'items': []})
    assert monitor.check(item) == '状态未确认'
    assert not calls


@pytest.mark.skipif(not os.environ.get('LISTING_DIAGNOSTIC_HOME'), reason='requires an isolated built Electron candidate')
def test_real_electron_diagnostic_identity_without_touching_prior_checkpoint(tmp_path, monkeypatch):
    release_root = os.environ['LISTING_DIAGNOSTIC_HOME']
    app = Path(release_root) / '聚水潭抖音上架.exe'
    tree = app.parent / 'resources' / 'app'
    package = json.loads((tree / 'package.json').read_text(encoding='utf8'))
    root = tmp_path / 'guard'
    roaming = tmp_path / 'roaming'
    data = roaming / 'jushuitan-douyin-publisher'
    old = activity(app)
    old['processId'] = os.getpid()  # The old identity cannot match this Python process.
    write_json(data / 'watchdog-activity.json', old)
    original = (data / 'watchdog-activity.json').read_bytes()
    target = {'mode': diagnostic.DIAGNOSTIC_MODE, 'executablePath': str(app), 'appVersion': package['version'],
              'executableSha256': hashlib.sha256(app.read_bytes()).hexdigest(),
              'appTreeSha256': listing.application_tree_digest(tree),
              'installationTreeSha256': listing.application_tree_digest(app.parent)}
    configure(root, app, target)
    assert diagnostic.bind_diagnostic_target(root, 'listing-1', str(app), target['appVersion'],
                                             target['executableSha256'], target['appTreeSha256'],
                                             target['installationTreeSha256'])
    monkeypatch.setenv('APPDATA', str(roaming))
    env = dict(os.environ, JST_PUBLISHER_TEST='1', JST_TEST_USER_DATA=str(data))
    child = subprocess.Popen([str(app), diagnostic.DIAGNOSTIC_ARGUMENT], env=env, cwd=str(app.parent),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        deadline = time.monotonic() + 30
        marker_file = data / 'watchdog-diagnostic.json'
        while not marker_file.exists() and time.monotonic() < deadline:
            assert child.poll() is None, 'diagnostic process exited before reporting its identity'
            time.sleep(.1)
        assert marker_file.exists()
        marker = json.loads(marker_file.read_text(encoding='utf8'))
        assert marker['processId'] == child.pid
        assert diagnostic.diagnostic_presence(str(app), data, target) == ('running', '诊断运行中 · 待核查', False)
        monitor = guard.Guard(root, launcher=lambda *_args, **_kwargs: pytest.fail('a live process must not be restarted'))
        item = {'id': 'listing-1', 'kind': 'listing', 'path': str(app), 'restart': True}
        assert monitor.check(item) == '诊断运行中 · 待核查'
        assert (data / 'watchdog-activity.json').read_bytes() == original
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)


@pytest.mark.skipif(not os.environ.get('SIYU_GUARD_TEST_EXE'), reason='requires an isolated packaged watchdog')
def test_packaged_guard_binds_only_matching_diagnostic_release(tmp_path):
    guard_exe = os.environ['SIYU_GUARD_TEST_EXE']
    app, _, target = release(tmp_path)
    root = tmp_path / 'guard'
    write_json(root / 'config.json', {'items': [{'id': 'listing-1', 'kind': 'listing',
               'path': str(app), 'enabled': True, 'restart': True}]})
    env = dict(os.environ, SIYU_GUARD_DATA_ROOT=str(root))
    args = [guard_exe, '--bind-listing-diagnostic', 'listing-1', str(app), target['appVersion'],
            target['executableSha256'], target['appTreeSha256'], target['installationTreeSha256']]
    result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=30, check=False,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert result.returncode == 0
    authority = root / 'listing-diagnostic-targets.json'
    before = authority.read_bytes()
    assert diagnostic.diagnostic_target(root, 'listing-1', str(app)) == target
    args[-1] = '0' * 64
    failed = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=30, check=False,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert failed.returncode != 0
    assert authority.read_bytes() == before
