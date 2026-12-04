import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
from pydantic import SecretStr
import pytest

from app.douyin_marketing_transport import exchange, verify_identity


def fixture_session():
    return SimpleNamespace(user_agent='synthetic-agent', cookies=[
        SimpleNamespace(name='sessionid', value=SecretStr('synthetic-cookie'), domain='.jinritemai.com', path='/'),
        SimpleNamespace(name='s_v_web_id', value=SecretStr('synthetic-fingerprint'), domain='.jinritemai.com', path='/'),
    ])


class Signer:
    def __init__(self):
        self.calls = []

    async def sign_raw(self, query, user_agent, **kwargs):
        self.calls.append((query, user_agent, kwargs))
        return 'synthetic-signature'


def test_read_uses_fixed_endpoint_local_session_and_shared_signer():
    seen = []
    signer = Signer()
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    status, response = asyncio.run(exchange(fixture_session(), signer, 'detail', {'activity_id': '123'}, transport=transport))
    assert status == 200 and response == {'code': 0} and len(seen) == 1
    request = seen[0]
    assert request.url.path == '/marketing/activity/v1/get_full_discount_activity'
    query = parse_qs(request.url.query.decode())
    assert query['activity_id'] == ['123'] and query['a_bogus'] == ['synthetic-signature']
    signed_query, user_agent, values = signer.calls[0]
    assert user_agent == 'synthetic-agent' and values == {'body': b'', 'aid': 4272, 'page_id': 6241}
    assert signed_query == request.url.query.decode().rsplit('&a_bogus=', 1)[0]
    assert 'synthetic-cookie' not in signed_query


def test_activity_list_uses_the_observed_platform_pagination_and_status():
    seen = []
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    asyncio.run(exchange(fixture_session(), Signer(), 'list', {'page': 1, 'page_size': 20}, transport=transport))
    assert seen[0].url.path == '/marketing/activity/v1/query_full_discount_activity'
    query = parse_qs(seen[0].url.query.decode())
    assert query['page'] == ['1'] and query['pageSize'] == ['20'] and query['activity_status'] == ['0']


def test_update_signs_the_exact_bytes_once_and_uses_the_fixed_route():
    seen, signer = [], Signer()
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    body = {'full_discount_activity': {'activity_id': '123', 'activity_products': [{'product_id': '1001'}]}}
    assert asyncio.run(exchange(fixture_session(), signer, 'update', body, transport=transport))[0] == 200
    assert len(seen) == len(signer.calls) == 1
    assert seen[0].method == 'POST' and seen[0].url.path == '/marketing/activity/v1/update_full_discount_activity'
    assert signer.calls[0][2]['body'] == seen[0].content and json.loads(seen[0].content) == body


def test_update_timeout_is_unknown_and_never_repeated():
    seen, signer = [], Signer()
    def lost(request):
        seen.append(request)
        raise httpx.ReadTimeout('synthetic timeout', request=request)
    with pytest.raises(RuntimeError, match='MARKETING_RESULT_UNKNOWN'):
        asyncio.run(exchange(fixture_session(), signer, 'update', {'full_discount_activity': {}},
                             transport=httpx.MockTransport(lost)))
    assert len(seen) == 1


def test_identity_must_match_the_expected_local_shop():
    session = fixture_session()
    good = httpx.MockTransport(lambda _request: httpx.Response(200, json={'code': 0, 'data': {'id': 123}}))
    assert asyncio.run(verify_identity(session, '123', transport=good))
    assert not asyncio.run(verify_identity(session, '456', transport=good))


def test_rejects_unknown_routes_invalid_ids_and_oversized_write_before_signing():
    signer = Signer()
    for operation, body in [('arbitrary', {}), ('detail', {'activity_id': '../unsafe'}),
                            ('update', {'full_discount_activity': {'x': 'x' * (4 * 1024 * 1024)}})]:
        with pytest.raises(ValueError):
            asyncio.run(exchange(fixture_session(), signer, operation, body))
    assert signer.calls == []
