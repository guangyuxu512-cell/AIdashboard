import time
from uuid import uuid4

import httpx

from siyu_guard.reporting import health_code, next_report_sequence, report_once
from siyu_guard.storage import write_json


def test_report_only_sends_selected_health_and_uses_existing_identity(tmp_path):
    guard, runtime = tmp_path / "guard", tmp_path / "runtime"
    device = uuid4()
    write_json(runtime / "config.json", {"server_url": "https://center.example", "device_id": str(device),
               "device_token_protected": "protected"})
    write_json(guard / "status.json", {"updated_at": time.time(), "items": [
        {"id": "rpa", "name": "店群", "kind": "rpa", "state": "运行中", "path": "private path"},
        {"id": "bit", "name": "比特", "kind": "bit", "state": "运行中 · 接口未确认"},
    ]})
    calls = []
    def factory(**options):
        assert options["follow_redirects"] is False
        return httpx.Client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(204)), **options)
    assert report_once(guard, runtime, lambda _: "synthetic-token", client_factory=factory)
    assert len(calls) == 1
    import json
    body = json.loads(calls[0].content)
    assert body["items"] == [
        {"id": "rpa", "name": "店群", "kind": "rpa", "state": "running"},
        {"id": "bit", "name": "比特", "kind": "bit", "state": "network_error"},
    ]
    assert b"private path" not in calls[0].content
    assert calls[0].headers["X-Device-ID"] == str(device)


def test_stale_status_untrusted_url_and_network_failure_do_not_report_or_raise(tmp_path):
    guard, runtime = tmp_path / "guard", tmp_path / "runtime"
    config = {"server_url": "http://insecure.example", "device_id": str(uuid4()), "device_token_protected": "x"}
    write_json(runtime / "config.json", config)
    write_json(guard / "status.json", {"updated_at": time.time(), "items": []})
    assert not report_once(guard, runtime, lambda _: "token")
    config["server_url"] = "https://center.example"
    write_json(runtime / "config.json", config)
    write_json(guard / "status.json", {"updated_at": time.time() - 50, "items": []})
    assert not report_once(guard, runtime, lambda _: "token")
    write_json(guard / "status.json", {"updated_at": time.time(), "items": []})
    def factory(**options):
        def fail(request):
            raise httpx.ConnectError("offline", request=request)
        return httpx.Client(transport=httpx.MockTransport(fail), **options)
    assert not report_once(guard, runtime, lambda _: "token", client_factory=factory)
    assert health_code("已退出 · 任务状态待核查") == "uncertain"
    assert health_code("已安全停止") == "offline"


def test_collector_status_distinguishes_offline_and_uncertain():
    assert health_code("心跳中断 · 窗口运行中") == "offline"
    assert health_code("心跳中断 · 任务待核查") == "uncertain"
    assert health_code("连接异常") == "network_error"


def test_listing_window_report_has_observation_without_local_process_details(tmp_path):
    import json
    guard, runtime = tmp_path / 'guard', tmp_path / 'runtime'
    write_json(runtime / 'config.json', {'server_url': 'https://center.example', 'device_id': str(uuid4()),
                                        'device_token_protected': 'protected'})
    observed = '2026-12-06T03:20:00+00:00'
    rows = [{'id': f'window-{i}', 'name': f'窗口 {i}', 'kind': 'listing_window',
             'state': 'valid' if i % 2 else 'unknown', 'observed_at': observed,
             'executablePath': 'private path'} for i in range(250)]
    write_json(guard / 'status.json', {'updated_at': time.time(), 'items': rows})
    calls = []
    def factory(**options):
        return httpx.Client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(204)), **options)
    assert report_once(guard, runtime, lambda _: 'synthetic-token', client_factory=factory)
    items = json.loads(calls[0].content)['items']
    assert len(items) == 250 and items[1]['observed_at'] == observed and items[1]['state'] == 'valid'
    assert b'private path' not in calls[0].content


def test_sequence_is_persisted_before_send_and_survives_restart_and_clock_regression(tmp_path):
    first = next_report_sequence(tmp_path, clock=lambda: 1000)
    second = next_report_sequence(tmp_path, clock=lambda: 900)
    third = next_report_sequence(tmp_path, clock=lambda: 2000)
    assert (first, second, third) == (1000, 1001, 2000)
    (tmp_path / 'report-sequence.json').write_text('{broken', encoding='utf-8')
    assert next_report_sequence(tmp_path, clock=lambda: 3000) is None


def test_corrupt_sequence_never_sends_a_new_snapshot(tmp_path):
    guard, runtime = tmp_path / 'guard', tmp_path / 'runtime'
    write_json(runtime / 'config.json', {'server_url': 'https://center.example', 'device_id': str(uuid4()),
                                        'device_token_protected': 'protected'})
    write_json(guard / 'status.json', {'updated_at': time.time(), 'items': []})
    (guard / 'report-sequence.json').write_text('{broken', encoding='utf-8')
    calls = []
    def factory(**options):
        return httpx.Client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(204)), **options)
    assert not report_once(guard, runtime, lambda _: 'synthetic-token', client_factory=factory)
    assert not calls
