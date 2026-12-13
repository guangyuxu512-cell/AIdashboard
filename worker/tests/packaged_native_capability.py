"""Run with a separately generated synthetic key and test-only frozen host."""
import base64
import hashlib
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
from threading import Thread
import zipfile
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization


@pytest.mark.skipif(not os.environ.get('NATIVE_SYNTHETIC_HOST'), reason='isolated frozen host not configured')
def test_frozen_helper_executes_only_signed_skill_and_preserves_large_numbers(tmp_path):
    executable = Path(os.environ['NATIVE_SYNTHETIC_HOST'])
    key = serialization.load_pem_private_key(Path(os.environ['NATIVE_SYNTHETIC_KEY']).read_bytes(), password=None)
    runtime = tmp_path / 'runtime'
    root = runtime / 'workstation-capability-packages'
    (root / 'archives').mkdir(parents=True)
    code = b'''import asyncio\nfrom app.contracts import ExecutionResult, ExecutionStatus\nSKILL_ID="douyin.compass_selection"\nINPUT_SCHEMA={"type":"object"}\nasync def execute(host, task):\n await asyncio.sleep(0.05)\n return ExecutionResult(status=ExecutionStatus.SUCCESS,result={"kind":SKILL_ID,"large":9007199254740993123})\n'''
    archive = tmp_path / 'signed-skill.zip'
    with zipfile.ZipFile(archive, 'w') as output:
        output.writestr('capability.py', code)
    data = archive.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    (root / 'archives' / f'{digest}.zip').write_bytes(data)
    unpacked = root / 'packages' / digest
    unpacked.mkdir(parents=True)
    (unpacked / 'capability.py').write_bytes(code)
    manifest = {'schema_version': 1, 'sequence': 1, 'packages': [{'skill_id': 'douyin.compass_selection',
        'version': '1.1.0', 'entrypoint': 'capability.py', 'host_api_version': 1,
        'sha256': digest, 'size': len(data)}]}
    raw = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    (root / 'active.json').write_text(json.dumps({'manifest': base64.b64encode(raw).decode(),
        'signature': base64.b64encode(key.sign(raw)).decode()}), encoding='utf-8')
    environment = {name: value for name, value in os.environ.items() if not name.upper().startswith('WORKER_')}
    environment.update({'WORKER_SERVER_URL': 'https://synthetic.invalid', 'WORKER_DEVICE_ID': str(uuid4()),
        'WORKER_DEVICE_TOKEN': 'synthetic-' + 'x' * 48, 'WORKER_RUNTIME_ROOT': str(runtime), 'APPDATA': str(tmp_path)})
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    process = subprocess.Popen([str(executable), '--native-capability-host'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, cwd=tmp_path, env=environment, creationflags=flags)
    try:
        assert process.stdin and process.stdout
        def send(body):
            process.stdin.write(json.dumps(body).encode() + b'\n')
            process.stdin.flush()
        def read():
            results = Queue()
            Thread(target=lambda: results.put(process.stdout.readline()), daemon=True).start()
            return json.loads(results.get(timeout=20))
        def exchange(body):
            send(body)
            return read()
        capabilities = exchange({'id': '1', 'action': 'list'})
        assert capabilities == {'id': '1', 'ok': True, 'skills': [{'skill_id': 'douyin.compass_selection', 'version': '1.1.0'}]}
        task = {'task_id': str(uuid4()), 'skill_id': 'douyin.compass_selection',
            'input': {'correlation_id': str(uuid4()), 'operation': 'categories'},
            'lease_until': (datetime.now(UTC) + timedelta(seconds=180)).isoformat(),
            'local_shops': [{'local_shop_id': 'a', 'platform': 'douyin', 'platform_shop_id': '1'}],
            'assets': [], 'result_delivery': 'operations_direct', 'direct_attempt': 1}
        for index in range(5):
            send({'id': f'run-{index}', 'action': 'run', 'task': {**task, 'task_id': str(uuid4())}})
        replies = [read() for _ in range(5)]
        assert {result['id'] for result in replies} == {f'run-{index}' for index in range(5)}
        for result in replies:
            assert result['ok'] is True
            terminal = json.loads(base64.b64decode(result['body_base64']))
            assert terminal['result']['large'] == 9007199254740993123
        # Exercise the real signed capability entrypoints in the frozen host,
        # including dynamic imports that static packaging cannot infer.
        source_root = Path(__file__).resolve().parents[1] / 'capabilities'
        packages = []
        for skill in ('douyin.compass_selection', 'douyin.merchant_products', 'douyin.marketing'):
            source = (source_root / skill.replace('.', '_') / 'capability.py').read_bytes()
            path = tmp_path / f'{skill}.zip'
            with zipfile.ZipFile(path, 'w') as output:
                output.writestr('capability.py', source)
            content = path.read_bytes()
            sha = hashlib.sha256(content).hexdigest()
            (root / 'archives' / f'{sha}.zip').write_bytes(content)
            directory = root / 'packages' / sha
            directory.mkdir()
            (directory / 'capability.py').write_bytes(source)
            version = '2.0.0' if skill == 'douyin.merchant_products' else '1.1.0'
            packages.append({'skill_id': skill, 'version': version, 'entrypoint': 'capability.py',
                             'host_api_version': 1, 'sha256': sha, 'size': len(content)})
        manifest = {'schema_version': 1, 'sequence': 2, 'packages': packages}
        raw = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
        (root / 'active.json').write_text(json.dumps({'manifest': base64.b64encode(raw).decode(),
            'signature': base64.b64encode(key.sign(raw)).decode()}), encoding='utf-8')
        capabilities = exchange({'id': 'real-list', 'action': 'list'})
        assert {item['skill_id'] for item in capabilities['skills']} == {
            'douyin.compass_selection', 'douyin.merchant_products', 'douyin.marketing'}
        unavailable = exchange({'id': 'health', 'action': 'health', 'task': {
            'local_shop_id': 'a', 'platform_shop_id': '1', 'revision': 'a' * 64}})
        assert unavailable == {'id': 'health', 'ok': False, 'error': 'CAPABILITY_UNAVAILABLE'}
        real = exchange({'id': 'real-run', 'action': 'run', 'task': task})
        terminal = json.loads(base64.b64decode(real['body_base64']))
        assert terminal['status'] == 'failed' and terminal['error_code'] in {
            'RPA_NOT_READY', 'RPA_HELPER_UNTRUSTED', 'RPA_SESSION_UNAVAILABLE'}
        product = exchange({'id': 'product-run', 'action': 'run', 'task': {**task,
            'skill_id': 'douyin.merchant_products',
            'input': {'correlation_id': str(uuid4()), 'operation': 'relist', 'product_id': '1001'}}})
        terminal = json.loads(base64.b64decode(product['body_base64']))
        assert terminal['status'] == 'failed' and terminal['error_code'] == 'PRODUCT_ACTION_UNAVAILABLE'
        marketing = exchange({'id': 'marketing-run', 'action': 'run', 'task': {**task,
            'skill_id': 'douyin.marketing', 'input': {'correlation_id': str(uuid4()), 'operation': 'list'}}})
        terminal = json.loads(base64.b64decode(marketing['body_base64']))
        assert terminal['status'] == 'failed' and terminal['error_code'] == 'SESSION_INVALID'
        gift = exchange({'id': 'gift-run', 'action': 'run', 'task': {**task,
            'skill_id': 'douyin.marketing', 'input': {'correlation_id': str(uuid4()), 'operation': 'add',
                'promotion_type': 'newcomer_gift', 'activity_id': '456',
                'gift_products': [{'product_id': '1001', 'amount_yuan': 2}]}}})
        terminal = json.loads(base64.b64decode(gift['body_base64']))
        assert terminal['status'] == 'failed' and terminal['error_code'] == 'SESSION_INVALID'
        # A changed capability is rejected even when its manifest was signed.
        real_path = root / 'packages' / packages[0]['sha256'] / 'capability.py'
        real_path.write_bytes(real_path.read_bytes() + b'# tampered\n')
        assert exchange({'id': '3', 'action': 'list'}) == {'id': '3', 'ok': False, 'error': 'CAPABILITY_UNAVAILABLE'}
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
