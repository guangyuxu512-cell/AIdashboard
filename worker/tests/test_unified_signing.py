import asyncio
import base64
import json
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest

from app.capability_host import CapabilityHost
from app.client import WorkerApiClient, WorkerApiError
from app.config import WorkerSettings
from app.precheck_request import build_precheck_request


def test_precheck_requests_preserve_operation_specific_query_and_body():
    cookie = 'sessionid=private-session; msToken=ms-value; s_v_web_id=fp-value'
    base = {'category_id': '123', 'title': '测试商品'}
    url, body = build_precheck_request(base, cookie)
    assert url.path == '/product/tproduct/getSchema'
    assert parse_qs(url.query.decode())['msToken'] == ['ms-value']
    assert 'private-session' not in str(url)
    model = json.loads(body)
    assert model['context']['category_id'] == '123' and model['model']['title']['value'] == '测试商品'
    for full in (False, True):
        url, body = build_precheck_request({**base, 'operation': 'tree', 'full_category_tree': full}, cookie)
        assert url.path.endswith('/categoryOptionsN') and not body
        assert parse_qs(url.query.decode())['display_all'] == ['1' if full else '0']
    with pytest.raises(ValueError, match='tree scope'):
        build_precheck_request({**base, 'operation': 'tree'}, cookie)
    url, body = build_precheck_request({**base, 'category_id': '0', 'operation': 'search'}, cookie)
    assert url.path.endswith('/searchCategoryN') and not body
    assert parse_qs(url.query.decode())['key'] == ['测试商品']
    url, body = build_precheck_request({**base, 'category_id': '0', 'operation': 'predict',
                                         'image_url': 'https://images.test/a.jpg'}, cookie)
    assert url.path.endswith('/predictCategoryN')
    assert json.loads(body)['pic'][0]['url'] == 'https://images.test/a.jpg'


def test_async_shared_signer_allows_fifteen_calls_in_flight():
    async def run():
        active = 0
        maximum = 0
        gate = asyncio.Event()

        async def signer(request):
            nonlocal active, maximum
            assert request.url.path == '/signing/v1/sign'
            body = json.loads(request.content)
            assert body['aid'] == 6383 and body['page_id'] == 6241
            assert base64.b64decode(body['body_base64']) == b''
            active += 1
            maximum = max(maximum, active)
            if active == 15:
                gate.set()
            await asyncio.wait_for(gate.wait(), timeout=3)
            active -= 1
            return httpx.Response(200, json={'signature': 'synthetic'})

        settings = WorkerSettings(server_url='https://center.test', signing_service_origin='https://signer.test/signing',
                                  device_id=uuid4(), device_token='synthetic-token')
        async with httpx.AsyncClient(transport=httpx.MockTransport(signer)) as client:
            api = WorkerApiClient(settings, signing_client=client)
            host = CapabilityHost(settings.device_id, api, None)
            values = await asyncio.gather(*(host.sign_compass_remote(f'page={n}', 'agent') for n in range(15)))
            await api.close()
        assert values == ['synthetic'] * 15 and maximum == 15
    asyncio.run(run())


def test_signer_failure_is_not_reported_as_a_shop_session_failure():
    async def run():
        settings = WorkerSettings(server_url='https://center.test', signing_service_origin='https://signer.test',
                                  device_id=uuid4(), device_token='synthetic-token')
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(503))) as client:
            api = WorkerApiClient(settings, signing_client=client)
            with pytest.raises(WorkerApiError) as error:
                await api.sign_raw('a=1', 'agent', aid=6383, page_id=6241)
            await api.close()
            assert error.value.code == 'SIGNER_UNAVAILABLE'
    asyncio.run(run())


def test_unbound_precheck_never_sends_session_to_old_center_endpoint():
    async def run():
        def reject(_request):
            pytest.fail('a precheck without direct task input must not send a request')
        settings = WorkerSettings(server_url='https://center.test', signing_service_origin='https://signer.test',
                                  device_id=uuid4(), device_token='synthetic-token')
        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            api = WorkerApiClient(settings, client=client, signing_client=client)
            with pytest.raises(WorkerApiError) as error:
                await api.sign_precheck(uuid4(), cookie='session=private', user_agent='agent')
            assert error.value.code == 'PRECHECK_INPUT_UNAVAILABLE'
            await api.close()
    asyncio.run(run())


def test_temporary_signer_outage_retries_but_bad_credentials_do_not(monkeypatch):
    async def run():
        calls = []
        async def no_wait(_seconds):
            pass
        monkeypatch.setattr('app.client.asyncio.sleep', no_wait)
        def signer(_request):
            calls.append(1)
            return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, json={'signature': 'ok'})
        settings = WorkerSettings(server_url='https://center.test', signing_service_origin='https://signer.test',
                                  device_id=uuid4(), device_token='synthetic-token')
        async with httpx.AsyncClient(transport=httpx.MockTransport(signer)) as client:
            api = WorkerApiClient(settings, signing_client=client)
            assert await api.sign_raw('a=1', 'agent', aid=6383, page_id=6241) == 'ok'
            await api.close()
        assert len(calls) == 3
        calls.clear()
        def denied(_request):
            calls.append(1)
            return httpx.Response(403)
        async with httpx.AsyncClient(transport=httpx.MockTransport(denied)) as client:
            api = WorkerApiClient(settings, signing_client=client)
            with pytest.raises(WorkerApiError) as error:
                await api.sign_raw('a=1', 'agent', aid=6383, page_id=6241)
            await api.close()
        assert error.value.code == 'SIGNER_AUTH_FAILED' and len(calls) == 1
    asyncio.run(run())


def test_large_signing_can_use_a_specific_timeout_without_changing_the_default():
    async def run():
        timeouts = []
        def signer(request):
            timeouts.append(request.extensions['timeout']['read'])
            return httpx.Response(200, json={'signature': 'ok'})
        settings = WorkerSettings(server_url='https://center.test', signing_service_origin='https://signer.test',
                                  device_id=uuid4(), device_token='synthetic-token')
        async with httpx.AsyncClient(transport=httpx.MockTransport(signer), timeout=5) as client:
            api = WorkerApiClient(settings, signing_client=client)
            assert await api.sign_raw('a=1', 'agent', aid=4272, page_id=6241) == 'ok'
            assert await api.sign_raw('a=1', 'agent', body=b'x' * 70000, aid=4272, page_id=6241,
                                      timeout_seconds=60) == 'ok'
            await api.close()
        assert timeouts == [5, 60]
    asyncio.run(run())
