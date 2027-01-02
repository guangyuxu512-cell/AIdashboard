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


def test_newcomer_gift_uses_observed_routes_and_signs_exact_write_bytes():
    seen, signer = [], Signer()
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    async def run():
        await exchange(fixture_session(), signer, 'gift_list', {'page': 1, 'page_size': 20}, transport=transport)
        await exchange(fixture_session(), signer, 'gift_record', {'activity_id': '456'}, transport=transport)
        await exchange(fixture_session(), signer, 'gift_detail', {'activity_id': '456'}, transport=transport)
        await exchange(fixture_session(), signer, 'gift_product', {'product_id': '1001', 'activity_id': '777',
            'apply_id': '456', 'start_time': 1, 'end_time': 2}, transport=transport)
        common = {'product_deductions': [{'product_id': '1001', 'shop_deduction_credit': 200}],
                  'apply_name': '新人礼金', 'activity_start_time': 1, 'activity_end_time': 2,
                  'deduction_discount_type': 0, 'participate_type': 1}
        await exchange(fixture_session(), signer, 'gift_check', {**common, 'activity_id': ''}, transport=transport)
        await exchange(fixture_session(), signer, 'gift_update', {**common, 'apply_id': '456',
            'full_shop_black_products': []}, transport=transport)
    asyncio.run(run())
    assert [r.url.path.rsplit('/', 1)[-1] for r in seen] == [
        'list_record', 'list_record', 'get_record_detail', 'search_product', 'check_deduction_create', 'edit_apply']
    assert parse_qs(seen[2].url.query.decode())['apply_id'] == ['456']
    assert parse_qs(seen[3].url.query.decode())['keyword'] == ['1001']
    assert all(signer.calls[index][2]['body'] == seen[index].content for index in (4, 5))
    assert json.loads(seen[5].content)['product_deductions'][0]['shop_deduction_credit'] == 200


def test_gift_unknown_update_is_never_repeated():
    seen = []
    def lost(request):
        seen.append(request)
        raise httpx.ReadTimeout('synthetic timeout', request=request)
    body = {'apply_id': '456', 'product_deductions': [], 'apply_name': '测试', 'activity_start_time': 1,
            'activity_end_time': 2, 'deduction_discount_type': 0, 'participate_type': 1}
    with pytest.raises(RuntimeError, match='MARKETING_RESULT_UNKNOWN'):
        asyncio.run(exchange(fixture_session(), Signer(), 'gift_update', body, transport=httpx.MockTransport(lost)))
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


def _sd_body(**overrides):
    body = {'activity_type': '26', 'business_code': 'OrdinaryTimeBuy', 'shop_stype': '1',
            'title': '常驻直降', 'begin_time': '2026-12-11 10:00:00', 'end_time': '2027-12-11 10:00:00',
            'pre_begin_time': '2026-12-11 10:00:00', 'order_expire_time': '1800',
            'promotion_goods': [{'cover': 'https://example.test/c.jpg', 'product_id': '1001',
                'title': '商品', 'channel_id': '0', 'channel_type': 0,
                'promotion_skus': [{'price': '4594', 'id': '2001', 'camp_stock_num': '0',
                                    'user_limit': '1'}]}],
            'time_set_type': '0', 'sold_out_type': '0', 'limit_stock_type': '1', 'config_scope': 0,
            'limit_num_type': 0, 'user_limit_type': 1, 'renew_switch_on': False,
            'from_page': 'marketing_tool_page_create', 'sync_create_activity_infos': []}
    body.update(overrides)
    return body


def test_single_discount_uses_observed_routes_and_signs_exact_write_bytes():
    seen, signer = [], Signer()
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    async def run():
        await exchange(fixture_session(), signer, 'sd_list', {'page': 1, 'page_size': 100}, transport=transport)
        await exchange(fixture_session(), signer, 'sd_detail', {'activity_id': '456'}, transport=transport)
        await exchange(fixture_session(), signer, 'sd_product',
                       {'start_time': 100, 'end_time': 200, 'page': 1}, transport=transport)
        await exchange(fixture_session(), signer, 'sd_sku_list',
                       {'product_ids': ['1001', '1002'], 'start_time': 100, 'end_time': 200},
                       transport=transport)
        await exchange(fixture_session(), signer, 'sd_create', _sd_body(), transport=transport)
    asyncio.run(run())
    paths = [request.url.path for request in seen]
    assert paths == ['/marketing/promotion/v1/listFlashWithTimeLimit',
                     '/marketing/promotion/v1/get_time_buy_detail',
                     '/marketing/activity/v1/query_available_product_v2',
                     '/marketing/promotion/v1/batch_query_sku_list_v2',
                     '/marketing/promotion/v1/createFlashAndGoods']
    assert parse_qs(seen[1].url.query.decode())['filter_unable_product'] == ['1']
    assert json.loads(seen[2].content) == {'start_time': '100', 'end_time': '200', 'activityToolType': 26,
                                           'page': 1, 'pageSize': 50, 'business_code': 'OrdinaryTimeBuy'}
    assert json.loads(seen[3].content) == {
        'channel_products': [{'product_id': '1001'}, {'product_id': '1002'}],
        'limit_stock_type': 1, 'activity_tool_type': 26, 'business_code': 'OrdinaryTimeBuy',
        'start_time': '100', 'end_time': '200'}
    assert json.loads(seen[4].content) == _sd_body()
    assert signer.calls[4][2]['body'] == seen[4].content
    for request in seen:
        assert parse_qs(request.url.query.decode())['_bid'] == ['ecom_market_shop']
        assert request.headers['referer'].endswith('/limitsales')
        assert request.headers['x-price-warning-uuid']


def test_single_discount_rejects_wrong_mode_fields_and_unknown_keys():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'code': 0}))
    wrong_mode = _sd_body()
    wrong_mode['promotion_goods'][0]['promotion_skus'] = [
        {'shop_svalue': '100', 'id': '2001', 'camp_stock_num': '0', 'user_limit': '1'}]
    with pytest.raises(ValueError):
        asyncio.run(exchange(fixture_session(), Signer(), 'sd_create', wrong_mode, transport=transport))
    with pytest.raises(ValueError):
        asyncio.run(exchange(fixture_session(), Signer(), 'sd_create',
                             _sd_body(unexpected='x'), transport=transport))
    with pytest.raises(ValueError):
        asyncio.run(exchange(fixture_session(), Signer(), 'sd_update', _sd_body(), transport=transport))
    amount_off = _sd_body(shop_stype='2')
    amount_off['promotion_goods'][0]['promotion_skus'] = [
        {'shop_svalue': '100', 'id': '2001', 'camp_stock_num': '0', 'user_limit': '1'}]
    asyncio.run(exchange(fixture_session(), Signer(), 'sd_create', amount_off, transport=transport))
    for body in [{'product_ids': [], 'start_time': 100, 'end_time': 200},
                 {'product_ids': ['1001', '1001'], 'start_time': 100, 'end_time': 200},
                 {'product_ids': ['../unsafe'], 'start_time': 100, 'end_time': 200},
                 {'product_ids': ['1001'], 'start_time': 200, 'end_time': 100}]:
        with pytest.raises(ValueError):
            asyncio.run(exchange(fixture_session(), Signer(), 'sd_sku_list', body, transport=transport))


def test_single_discount_write_timeout_is_unknown():
    def lost(request):
        raise httpx.ReadTimeout('synthetic timeout', request=request)
    with pytest.raises(RuntimeError, match='MARKETING_RESULT_UNKNOWN'):
        asyncio.run(exchange(fixture_session(), Signer(), 'sd_create', _sd_body(),
                             transport=httpx.MockTransport(lost)))


def test_sd_validate_builds_captured_bodies():
    seen = []
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    products = [{'product_id': '1001', 'channel_id': '0', 'channel_type': 0,
                 'skus': [{'sku_id': '2001', 'discount_type': 3, 'discount_value': 700}]}]
    async def run():
        await exchange(fixture_session(), Signer(), 'sd_validate',
                       {'validate_type': 1, 'start_time': 10, 'end_time': 20,
                        'campaign_id': '654', 'products': products}, transport=transport)
        await exchange(fixture_session(), Signer(), 'sd_validate',
                       {'validate_type': 3, 'start_time': 10, 'end_time': 20,
                        'campaign_id': None, 'products': products}, transport=transport)
    asyncio.run(run())
    assert [r.url.path for r in seen] == ['/marketing/promotion/v1/check_promotion_validation'] * 2
    first, second = (json.loads(r.content) for r in seen)
    assert first == {'validate_type': 1, 'participate_type': 1, 'activity_tool_type': 26,
                     'start_time': 10, 'end_time': 20,
                     'product_infos': [{'product_id': '1001', 'channel_type': 0, 'channel_id': '0'}],
                     'current_activity_id': '654'}
    assert second['product_infos'][0]['sku_infos'] == [
        {'sku_id': '2001', 'discount_info': {'discount_type': 3, 'discount_value': '700'}}]
    assert 'current_activity_id' not in second


def test_sd_price_check_builds_captured_body_and_product_carries_campaign():
    seen = []
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    async def run():
        await exchange(fixture_session(), Signer(), 'sd_price_check',
                       {'start_time': 10, 'end_time': 20, 'title': '常驻直降', 'product_id': '1001',
                        'channel_id': '0', 'channel_type': 0, 'sku_id': '2001',
                        'activity_price_fen': 4594}, transport=transport)
        await exchange(fixture_session(), Signer(), 'sd_product',
                       {'start_time': 10, 'end_time': 20, 'page': 1, 'campaign_id': '654'},
                       transport=transport)
    asyncio.run(run())
    assert seen[0].url.path == '/marketing/common/v1/activity_promotion_check'
    body = json.loads(seen[0].content)
    item = body['promotion_subject_info']['promotion_subject_item_info_list'][0]
    assert item['promotion_subject_id'] == '1001_0_0_2001'
    assert item['discount_rule_list'][0]['discount_info']['activity_price_discount'] == {
        'discount_type': 2, 'discount_value': 4594}
    assert body['activity_promotion_check_scene'] == 'price_input_value_change'
    assert json.loads(seen[1].content)['activity_id'] == '654'


def test_sd_new_routes_reject_malformed_bodies_before_signing():
    signer = Signer()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'code': 0}))
    bad_calls = [
        ('sd_validate', {'validate_type': 2, 'start_time': 1, 'end_time': 2,
                         'campaign_id': None, 'products': []}),
        ('sd_validate', {'validate_type': 3, 'start_time': 1, 'end_time': 2, 'campaign_id': None,
                         'products': [{'product_id': '1001', 'channel_id': '0', 'channel_type': 0,
                                       'skus': [{'sku_id': '2001', 'discount_type': 3,
                                                 'discount_value': '700'}]}]}),
        ('sd_price_check', {'start_time': 1, 'end_time': 2, 'title': 'x', 'product_id': '1001',
                            'channel_id': '0', 'channel_type': 0, 'sku_id': '2001',
                            'activity_price_fen': '4594'}),
        ('sd_product', {'start_time': 1, 'end_time': 2, 'page': 1, 'campaign_id': '../x'}),
    ]
    for operation, body in bad_calls:
        with pytest.raises(ValueError, match='invalid marketing body'):
            asyncio.run(exchange(fixture_session(), signer, operation, body, transport=transport))
    assert signer.calls == []


def _gift_create_body(**overrides):
    body = {'activity_id': '7089387213862994213',
            'product_deductions': [{'name': '计时器', 'img': 'https://example.test/t.png',
                                    'product_id': '1001', 'shop_deduction_credit': 100}],
            'apply_name': '新人礼金', 'activity_start_time': 100, 'activity_end_time': 200,
            'deduction_discount_type': 0, 'create_source': 'marketing_tool_page_create',
            'participate_type': 1}
    body.update(overrides)
    return body


def test_gift_create_routes_use_captured_bodies_and_allowance_referer():
    seen, signer = [], Signer()
    transport = httpx.MockTransport(lambda request: (seen.append(request), httpx.Response(200, json={'code': 0}))[1])
    products = [{'product_id': '1001', 'credit_fen': 100}]
    async def run():
        await exchange(fixture_session(), signer, 'gift_template', {}, transport=transport)
        await exchange(fixture_session(), signer, 'gift_available',
                       {'product_ids': ['1001'], 'start_time': 100, 'end_time': 200}, transport=transport)
        for validate_type in (2, 3, 1):
            await exchange(fixture_session(), signer, 'gift_validate',
                           {'validate_type': validate_type, 'start_time': 100, 'end_time': 200,
                            'gift_products': products}, transport=transport)
        await exchange(fixture_session(), signer, 'gift_check', _gift_create_body(), transport=transport)
        await exchange(fixture_session(), signer, 'gift_create',
                       _gift_create_body(full_shop_black_products=[], renew_switch_on=False),
                       transport=transport)
    asyncio.run(run())
    assert [r.url.path for r in seen] == [
        '/marketing/shop_smart_activity/v1/list_available_activity',
        '/marketing/activity/v1/query_available_product_v2',
        '/marketing/promotion/v1/check_promotion_validation',
        '/marketing/promotion/v1/check_promotion_validation',
        '/marketing/promotion/v1/check_promotion_validation',
        '/marketing/union_allowance/v1/check_deduction_create',
        '/marketing/union_allowance/v1/create_apply']
    query = parse_qs(seen[0].url.query.decode())
    assert query['page'] == ['1'] and query['page_size'] == ['15']
    assert query['shop_smart_activity_types[]'] == ['21']
    assert json.loads(seen[1].content) == {'start_time': '100', 'end_time': '200',
                                           'activityToolType': 4, 'page': 1, 'pageSize': 50,
                                           'product_str_list': ['1001']}
    assert json.loads(seen[2].content) == {'participate_type': 1, 'activity_tool_type': 4,
                                           'activity_tool_discount_type': 1, 'validate_type': 2,
                                           'product_infos': [{'product_id': '1001', 'credit': 100}],
                                           'start_time': 100, 'end_time': 200}
    assert json.loads(seen[3].content)['validate_type'] == 3
    assert json.loads(seen[4].content) == {'validate_type': 1, 'participate_type': 1,
                                           'activity_tool_type': 4, 'start_time': 100, 'end_time': 200,
                                           'product_infos': [{'product_id': '1001', 'channel_type': 0,
                                                              'channel_id': '0'}]}
    assert json.loads(seen[5].content) == _gift_create_body()
    assert json.loads(seen[6].content) == _gift_create_body(full_shop_black_products=[],
                                                             renew_switch_on=False)
    assert signer.calls[6][2]['body'] == seen[6].content
    assert seen[0].headers['referer'].endswith('/ffa/marketing/union/allowance/home')
    for request in seen[1:]:
        assert request.headers['referer'].endswith('/ffa/marketing/union/allowance/create')
        assert request.headers['x-price-warning-uuid']


def test_gift_create_routes_reject_malformed_bodies_before_signing():
    signer = Signer()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'code': 0}))
    create = _gift_create_body(full_shop_black_products=[], renew_switch_on=False)
    bad_calls = [
        ('gift_template', {'page': 1}),
        ('gift_available', {'product_ids': [], 'start_time': 1, 'end_time': 2}),
        ('gift_available', {'product_ids': ['../x'], 'start_time': 1, 'end_time': 2}),
        ('gift_validate', {'validate_type': 4, 'start_time': 1, 'end_time': 2,
                           'gift_products': [{'product_id': '1001', 'credit_fen': 100}]}),
        ('gift_validate', {'validate_type': 2, 'start_time': 1, 'end_time': 2,
                           'gift_products': [{'product_id': '1001', 'credit_fen': 150}]}),
        ('gift_check', _gift_create_body(create_source='other')),
        ('gift_check', _gift_create_body(activity_id='')),
        ('gift_create', _gift_create_body()),
        ('gift_create', {**create, 'unexpected': 1}),
        ('gift_create', {**create, 'full_shop_black_products': ['1002']}),
        ('gift_create', {**create, 'renew_switch_on': 'false'}),
        ('gift_create', {**create, 'participate_type': 2}),
        ('gift_create', {**create, 'product_deductions': [
            {'name': '计时器', 'img': 'https://example.test/t.png', 'product_id': '1001',
             'shop_deduction_credit': 150}]}),
        ('gift_create', {**create, 'product_deductions': [
            {'product_id': '1001', 'shop_deduction_credit': 100}]}),
    ]
    for operation, body in bad_calls:
        with pytest.raises(ValueError, match='invalid marketing'):
            asyncio.run(exchange(fixture_session(), signer, operation, body, transport=transport))
    assert signer.calls == []


def test_gift_create_timeout_is_unknown_and_never_repeated():
    seen = []
    def lost(request):
        seen.append(request)
        raise httpx.ReadTimeout('synthetic timeout', request=request)
    body = _gift_create_body(full_shop_black_products=[], renew_switch_on=True)
    with pytest.raises(RuntimeError, match='MARKETING_RESULT_UNKNOWN'):
        asyncio.run(exchange(fixture_session(), Signer(), 'gift_create', body,
                             transport=httpx.MockTransport(lost)))
    assert len(seen) == 1


def test_coupon_routes_are_bound_to_the_id_and_send_only_new_goods():
    requests = []
    transport = httpx.MockTransport(lambda r: (requests.append(r), httpx.Response(200, json={'code': 0}))[1])
    key = '1234567890123456789'
    data = {'coupon_meta_id': key, 'action': 3, 'support_type': 1, 'channel': 0, 'goodsScope': 1,
            'ignore': False, 'goods': ['1005'], 'favoured_type': 42, 'sync_create_activity_infos': []}
    for op, payload in [('coupon_list', {'page': 1, 'page_size': 5}),
                        ('coupon_detail', {'coupon_meta_id': key}), ('coupon_append', data)]:
        asyncio.run(exchange(fixture_session(), Signer(), op, payload, transport=transport))
    assert [r.method for r in requests] == ['GET', 'GET', 'POST']
    params = requests[0].url.params
    assert params['page'] == '1' and params['size'] == '5'
    assert params.get_list('favoured_type') == ['0'] and 'status' not in params
    assert 'favoured_type' not in requests[1].url.params
    assert requests[1].url.path == requests[2].url.path == '/marketing/coupons/v1/shopcoupons/' + key
    assert 'coupon_meta_id' not in json.loads(requests[2].content)
    for invalid in (dict(data, action=2), dict(data, ignore=True), dict(data, support_type=5)):
        with pytest.raises(ValueError):
            asyncio.run(exchange(fixture_session(), Signer(), 'coupon_append', invalid, transport=transport))
    assert len(requests) == 3
