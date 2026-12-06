"""Explicit local integration checks for separately built candidate packages."""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from siyu_guard import guard, listing, listing_diagnostic as diagnostic
from siyu_guard.storage import write_json


def configure(root, app, target):
    write_json(root / 'config.json', {'items': [{'id': 'listing-1', 'kind': 'listing',
               'path': str(app), 'enabled': True, 'restart': True}]})
    write_json(root / 'listing-diagnostic-targets.json', {'version': 1, 'targets': {'listing-1': target}})


@pytest.mark.skipif(not os.environ.get('LISTING_DIAGNOSTIC_HOME'), reason='requires an isolated built Electron candidate')
def test_real_electron_diagnostic_identity_without_touching_prior_checkpoint(tmp_path, monkeypatch):
    app = Path(os.environ['LISTING_DIAGNOSTIC_HOME']) / '聚水潭抖音上架.exe'
    tree = app.parent / 'resources' / 'app'
    package = json.loads((tree / 'package.json').read_text(encoding='utf8'))
    root, roaming = tmp_path / 'guard', tmp_path / 'roaming'
    data = roaming / 'jushuitan-douyin-publisher'
    old = {'version': 1, 'processId': os.getpid(), 'processStartedAt': 1.0,
           'executablePath': str(app), 'activeCount': 1, 'uncertain': True,
           'appVersion': '0.3.46', 'executableSha256': 'a' * 64, 'appTreeSha256': 'b' * 64}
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
