import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest

from app.contracts import ExecutionStatus, LocalShopContext, WorkerTask


ENTRY = Path(__file__).resolve().parents[1] / 'capabilities/douyin_marketing/capability.py'
spec = importlib.util.spec_from_file_location('single_marketing_test', ENTRY)
capability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capability)

BEGIN, END = 1796806014, 1799398014


def sku_row(sku_id, origin, fixed, *, discount_type=3, user_limit=1, cut=None):
    if cut is None:
        cut = origin - fixed if discount_type == 3 else 0
    return {'sku_info': {'sku_id': sku_id, 'origin_price': origin, 'activity_fixed_price': fixed,
                         'stock_num': 10},
            'activity_rule': {'discount_rule_list': [{'discount_threshold': {},
                'discount_info': {'activity_price_discount': {'discount_type': discount_type,
                    'discount_value': cut}}, 'discount_level': 0}],
                'campaign_resource': {'user_limit': {'trade_limit': {'user_limit': user_limit}}}}}


def product_row(product_id, skus):
    return {'product_info': {'product_id': product_id, 'channel_id': '0', 'channel_type': 0,
                             'name': f'商品{product_id}', 'cover': 'https://example.test/c.jpg',
                             'max_price': 9999, 'min_price': 1, 'stock_num': 10},
            'activity_sku_list': skus}


def detail_payload(products, *, activity_id='456', campaign_id='654', status=2, code='OrdinaryTimeBuy'):
    return {'code': 0, 'data': {'time_buy_activity_detail': {
        'activity_info': {'activity_id': activity_id, 'activity_name': '常驻直降', 'activity_code': code,
                          'status': status},
        'activity_time': {'start_time': BEGIN, 'end_time': END, 'warm_up_time': BEGIN},
        'activity_common_config': {'campaign_id': campaign_id},
        'time_buy_extra_config': {'renew_switch_on': True, 'order_expire_time': 1800,
                                  'time_set_type': 0, 'sold_out_type': 0},
        'activity_product_list': products}}}


class Host:
    def __init__(self):
        self.products = [product_row('1001', [sku_row('2001', 4694, 4594),
                                              sku_row('2009', 1295, 595, user_limit=5)])]
        self.available = {
            '1002': {'product_id': '1002', 'name': '新商品', 'img': 'https://example.test/2.jpg',
                     'skus': None, 'sku_cnt': 1, 'allow': True, 'in_campaign': 0,
                     'reject_type': 0, 'reject_msg': '', 'is_not_for_sale': False, 'status': 0},
            '1003': {'product_id': '1003', 'name': '创建商品', 'img': 'https://example.test/3.jpg',
                     'skus': None, 'sku_cnt': 1, 'allow': True, 'in_campaign': 0,
                     'reject_type': 0, 'reject_msg': '', 'is_not_for_sale': False, 'status': 0},
        }
        self.sku_lists = {
            '1002': [{'sku_id': '2002', 'origin_price': 1080}],
            '1003': [{'sku_id': '2003', 'origin_price': 2000}],
        }
        self.calls = []
        self.validate_block = False
        self.price_risk = False
        self.shark_block = False
        self.refusal_code = None
        self.warning = False
        self.changed = False
        self.corrupt = False
        self.created = None

    async def read_session(self, local, platform):
        assert (local, platform) == ('local-a', '123')
        return object()

    async def verify_marketing_identity(self, _session, platform):
        return platform == '123'

    async def marketing_request(self, _session, operation, data):
        self.calls.append((operation, deepcopy(data)))
        if operation == 'sd_detail':
            products = deepcopy(self.products)
            if self.changed and sum(op == 'sd_detail' for op, _ in self.calls) > 1:
                products[0]['product_info']['name'] = '并发修改'
            return 200, detail_payload(products, activity_id=data['activity_id'],
                                       campaign_id='778' if self.created else '654')
        if operation == 'sd_list':
            return 200, {'code': 0, 'data': {'flash_list': [
                {'merchant_activity_id': '456', 'campaign_id': '654', 'title': '常驻直降',
                 'begin_time': '2026-12-09 16:46:54', 'end_time': '2027-01-08 16:46:54', 'status': 2,
                 'shop_stype': 2, 'business_code': 'OrdinaryTimeBuy', 'product_total': len(self.products),
                 'renew_result': {'renew_switch_on': True}},
                {'merchant_activity_id': '999', 'title': '限量活动', 'begin_time': '2026-12-09 16:46:54',
                 'end_time': '2026-12-16 16:46:54', 'status': 2, 'shop_stype': 2,
                 'business_code': 'LimitQuantity', 'product_total': 1}]}}
        if operation == 'sd_product':
            return 200, {'code': 0, 'data': list(self.available.values()) if data['page'] == 1 else []}
        if operation == 'sd_sku_list':
            return 200, {'code': 0, 'data': [
                {'product_id': product_id, 'channel_id': '0', 'channel_type': 0,
                 'title': f'商品{product_id}',
                 'sku_list': deepcopy(self.sku_lists.get(product_id, []))}
                for product_id in data['product_ids']]}
        if operation == 'sd_validate':
            info = {'reason': 'overlap'} if self.validate_block else None
            return 200, {'code': 0, 'data': {'activity_check_info': info}}
        if operation == 'sd_price_check':
            price = data['activity_price_fen']
            mapping = {key: {key: {'sku_final_price_info': {'sku_final_price': price}}}
                       for key in ('general_final_price_info', 'lowest_final_price_info')}
            return 200, {'code': 0, 'data': {'promotion_subject_check_res': {
                'promotion_subject_item_check_res_list': [{
                    'promotion_subject_id': f"{data['product_id']}_0_0_{data['sku_id']}",
                    'promotion_check_res_code': 'PRICE_RISK' if self.price_risk else '',
                    'promotion_check_res_desc': '价格风险' if self.price_risk else '',
                    'option_to_data_mapping': mapping}]}}}
        if operation == 'sd_check':
            return 200, {'code': 0, 'data': {'price_warning': {'reason': 'review'} if self.warning else None,
                                             'campaign_check_res': {}}}
        if operation == 'sd_create':
            self.created = data
            rows = []
            for item in data['promotion_goods']:
                skus = []
                for sku in item['promotion_skus']:
                    if 'shop_svalue' in sku:
                        origin = next(s['origin_price'] for s in self.sku_lists[item['product_id']]
                                      if s['sku_id'] == sku['id'])
                        skus.append(sku_row(sku['id'], origin, origin - int(sku['shop_svalue']),
                                            discount_type=3))
                    else:
                        skus.append(sku_row(sku['id'], int(sku['price']) + 100, int(sku['price']),
                                            discount_type=2))
                rows.append(product_row(item['product_id'], skus))
            self.products = rows
            return 200, {'code': 0, 'data': {'campagin_id': '777', 'is_processing': False,
                                        'shark_result': {'shark_type': 'pass'}}}
        if operation == 'sd_update':
            mode = 3 if data['shop_stype'] == '2' else 2
            rows = []
            for item in data['promotion_goods']:
                skus = []
                for sku in item['promotion_skus']:
                    old = next((s for p in self.products for s in p['activity_sku_list']
                                if s['sku_info']['sku_id'] == sku['id']), None)
                    available = next((s for rows in self.sku_lists.values() for s in rows
                                      if s['sku_id'] == sku['id']), None)
                    origin = (old['sku_info']['origin_price'] if old
                              else available['origin_price'] if available else int(sku.get('price', 0)) + 100)
                    fixed = origin - int(sku['shop_svalue']) if mode == 3 else int(sku['price'])
                    skus.append(sku_row(sku['id'], origin, fixed, discount_type=mode,
                                        user_limit=int(sku['user_limit'])))
                rows.append(product_row(item['product_id'], skus))
            self.products = rows[1:] if self.corrupt else rows
            if self.refusal_code is not None:
                return 200, {'code': self.refusal_code, 'msg': 'refused'}
            shark = {'shark_type': 'block' if self.shark_block else 'pass'}
            return 200, {'code': 0, 'data': {'data': None, 'shark_result': shark}}
        raise AssertionError('unexpected endpoint')


def task(operation='add', **values):
    defaults = {'activity_id': '456', 'discount_products': [
        {'product_id': '1002', 'skus': [{'sku_id': '2002', 'listing_price_fen': 1080,
                                         'activity_price_fen': 980}]}]} if operation == 'add' else {}
    return WorkerTask(task_id=uuid4(), skill_id=capability.SKILL_ID,
        input={'correlation_id': str(uuid4()), 'operation': operation,
               'promotion_type': 'single_discount', **defaults, **values},
        lease_until=datetime.now(UTC) + timedelta(seconds=180), result_delivery='operations_direct',
        direct_attempt=1,
        local_shops=[LocalShopContext(local_shop_id='local-a', platform='douyin', platform_shop_id='123')])


def execute(host, value=None):
    return asyncio.run(capability.execute(host, value or task()))


def test_list_filters_ordinary_and_detail_returns_sku_prices():
    host = Host()
    listed = execute(host, task('list'))
    assert listed.status == ExecutionStatus.SUCCESS
    items = listed.result['data']['items']
    assert len(items) == 1 and items[0]['mode'] == 'amount_off' and items[0]['renew'] is True
    assert items[0]['start_time'] == BEGIN
    detail = execute(host, task('list', activity_id='456'))
    assert detail.status == ExecutionStatus.SUCCESS
    sku = detail.result['data']['items'][0]['skus'][0]
    assert sku == {'product_id': '1001', 'sku_id': '2001', 'origin_price_fen': 4694,
                   'activity_price_fen': 4594, 'user_limit': 1}


def test_add_keeps_originals_and_uses_amount_off_mode():
    host = Host()
    result = execute(host)
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert data['added_product_ids'] == ['1002'] and data['after_count'] == 2
    update = next(payload for op, payload in host.calls if op == 'sd_update')
    assert update['shop_stype'] == '2' and update['begin_time'] == '2026-12-09 16:46:54'
    assert update['renew_switch_on'] is True
    goods = {item['product_id']: item for item in update['promotion_goods']}
    assert goods['1001']['promotion_skus'][1]['shop_svalue'] == '700'
    assert goods['1001']['promotion_skus'][1]['user_limit'] == '5'
    assert goods['1002']['promotion_skus'][0]['shop_svalue'] == '100'
    assert [op for op, _ in host.calls].count('sd_update') == 1
    sku_call = next(payload for op, payload in host.calls if op == 'sd_sku_list')
    assert sku_call == {'product_ids': ['1002'], 'start_time': BEGIN, 'end_time': END}


def test_add_price_correction_counts_as_updated():
    host = Host()
    result = execute(host, task(discount_products=[
        {'product_id': '1001', 'skus': [{'sku_id': '2001', 'listing_price_fen': 4694,
                                         'activity_price_fen': 4494}]}]))
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result['data']['updated_product_ids'] == ['1001']
    update = next(payload for op, payload in host.calls if op == 'sd_update')
    skus = {sku['id']: sku for sku in update['promotion_goods'][0]['promotion_skus']}
    assert skus['2001']['shop_svalue'] == '200' and skus['2009']['shop_svalue'] == '700'


def test_add_already_at_target_skips_write():
    host = Host()
    result = execute(host, task(discount_products=[
        {'product_id': '1001', 'skus': [{'sku_id': '2001', 'listing_price_fen': 4694,
                                         'activity_price_fen': 4594}]}]))
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result['data']['already_product_ids'] == ['1001']
    assert not any(op == 'sd_update' for op, _ in host.calls)


def test_create_builds_amount_off_activity_and_reads_back():
    host = Host()
    result = execute(host, task('create', title='常驻直降', duration_days=365, discount_products=[
        {'product_id': '1003', 'skus': [{'sku_id': '2003', 'listing_price_fen': 2000,
                                         'activity_price_fen': 1900}]}]))
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert data['activity_id'] == '777' and data['after_count'] == 1
    assert host.created['shop_stype'] == '2' and host.created['business_code'] == 'OrdinaryTimeBuy'
    sku = host.created['promotion_goods'][0]['promotion_skus'][0]
    assert sku['shop_svalue'] == '100' and 'price' not in sku
    detail = execute(host, task('list', activity_id='777'))
    assert detail.result['data']['mode'] == 'amount_off'


def test_create_rejects_non_one_yuan_cut():
    host = Host()
    result = execute(host, task('create', title='常驻直降', duration_days=365, discount_products=[
        {'product_id': '1003', 'skus': [{'sku_id': '2003', 'listing_price_fen': 2000,
                                         'activity_price_fen': 1800}]}]))
    assert result.error_code == 'PRICE_GUARDRAIL'
    assert not any(op in {'sd_check', 'sd_create'} for op, _ in host.calls)


def test_remove_preserves_remaining_products():
    host = Host()
    host.products.append(product_row('1002', [sku_row('2002', 1080, 980)]))
    result = execute(host, task('remove', activity_id='456', product_ids=['1001', '1009']))
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert data['removed_product_ids'] == ['1001'] and data['absent_product_ids'] == ['1009']
    assert data['after_count'] == 1


def test_check_warning_and_concurrent_change_block_write():
    host = Host()
    host.warning = True
    assert execute(host).error_code == 'PREFLIGHT_REJECTED'
    host = Host()
    host.changed = True
    assert execute(host).error_code == 'ACTIVITY_CHANGED'
    assert not any(op == 'sd_update' for op, _ in host.calls)


def test_corrupt_readback_is_unknown():
    host = Host()
    host.corrupt = True
    assert execute(host).error_code == 'MARKETING_RESULT_UNKNOWN'


def test_listing_price_mismatch_is_guardrail_failure():
    host = Host()
    result = execute(host, task(discount_products=[
        {'product_id': '1002', 'skus': [{'sku_id': '2002', 'listing_price_fen': 1180,
                                         'activity_price_fen': 1080}]}]))
    assert result.error_code == 'PRICE_GUARDRAIL'
    assert not any(op in {'sd_check', 'sd_update'} for op, _ in host.calls)


def test_empty_sku_detail_blocks_write():
    host = Host()
    host.sku_lists['1002'] = []
    result = execute(host)
    assert result.error_code == 'PRODUCT_INELIGIBLE'
    assert 'SKU明细不可用' in result.error_message
    assert not any(op in {'sd_check', 'sd_update'} for op, _ in host.calls)


def test_sku_detail_missing_requested_sku_blocks_write():
    host = Host()
    host.sku_lists['1002'] = [{'sku_id': '2999', 'origin_price': 1080}]
    result = execute(host)
    assert result.error_code == 'PRODUCT_INELIGIBLE'
    assert 'SKU不在可添加范围' in result.error_message
    assert not any(op in {'sd_check', 'sd_update'} for op, _ in host.calls)


@pytest.mark.parametrize('patch', [
    {'discount_products': [{'product_id': '1002', 'skus': [
        {'sku_id': '2002', 'listing_price_fen': 1080, 'activity_price_fen': 1070}]}]},
    {'operation': 'create'},
    {'operation': 'remove', 'discount_products': []},
    {'discount_tenths': 50},
])
def test_invalid_single_discount_input(patch):
    value = task()
    value.input.update(patch)
    if patch.get('operation') == 'remove':
        value.input['product_ids'] = []
    assert execute(Host(), value).error_code == 'MARKETING_VALIDATION_FAILED'


def test_validate_block_stops_before_check_and_write():
    host = Host()
    host.validate_block = True
    result = execute(host)
    assert result.error_code == 'PREFLIGHT_REJECTED'
    assert 'validate_type=1' in result.error_message
    ops = [op for op, _ in host.calls]
    assert ops.count('sd_validate') == 1
    assert not any(op in {'sd_check', 'sd_update'} for op in ops)


def test_validate_runs_both_types_with_campaign_and_candidate_skus():
    host = Host()
    assert execute(host).status == ExecutionStatus.SUCCESS
    validations = [payload for op, payload in host.calls if op == 'sd_validate']
    assert [item['validate_type'] for item in validations] == [1, 3]
    assert all(item['campaign_id'] == '654' for item in validations)
    products = {item['product_id']: item for item in validations[1]['products']}
    assert {sku['sku_id']: sku['discount_value'] for sku in products['1001']['skus']} == {
        '2001': 100, '2009': 700}
    assert products['1002']['skus'][0]['discount_type'] == 3
    product_call = next(payload for op, payload in host.calls if op == 'sd_product')
    assert product_call['campaign_id'] == '654'


def test_price_risk_blocks_and_finals_are_recorded():
    host = Host()
    host.price_risk = True
    result = execute(host)
    assert result.error_code == 'PREFLIGHT_REJECTED'
    assert '价格风险' in result.error_message
    assert not any(op in {'sd_validate', 'sd_check', 'sd_update'} for op, _ in host.calls)
    host = Host()
    result = execute(host)
    assert result.status == ExecutionStatus.SUCCESS
    entry = result.result['data']['sku_prices'][0]
    assert entry['general_final_price_fen'] == 980 and entry['lowest_final_price_fen'] == 980


def test_price_changed_original_keeps_its_cut():
    host = Host()
    # Listing price rose after the activity started: origin 1395, fixed still
    # 595, original cut 700 (origin - fixed would wrongly recompute to 800).
    host.products[0]['activity_sku_list'][1] = sku_row('2009', 1395, 595, user_limit=5, cut=700)
    result = execute(host)
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result['data']['preserved_originals'] is True
    update = next(payload for op, payload in host.calls if op == 'sd_update')
    goods = {item['product_id']: item for item in update['promotion_goods']}
    assert goods['1001']['promotion_skus'][1]['shop_svalue'] == '700'


def test_new_sku_on_existing_product_is_price_checked():
    host = Host()
    host.sku_lists['1001'] = [{'sku_id': '2010', 'origin_price': 3000}]
    result = execute(host, task(discount_products=[
        {'product_id': '1001', 'skus': [{'sku_id': '2010', 'listing_price_fen': 3100,
                                         'activity_price_fen': 3000}]}]))
    assert result.error_code == 'PRICE_GUARDRAIL'
    assert not any(op in {'sd_check', 'sd_update'} for op, _ in host.calls)
    result = execute(host, task(discount_products=[
        {'product_id': '1001', 'skus': [{'sku_id': '2010', 'listing_price_fen': 3000,
                                         'activity_price_fen': 2900}]}]))
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result['data']['updated_product_ids'] == ['1001']


def test_ineligible_selection_signals_block_write():
    host = Host()
    host.available['1002']['in_campaign'] = 1
    result = execute(host)
    assert result.error_code == 'PRODUCT_INELIGIBLE' and '已在其他活动' in result.error_message
    host = Host()
    del host.available['1002']['allow']
    assert execute(host).error_code == 'PRODUCT_INELIGIBLE'
    host = Host()
    host.available['1002']['reject_type'] = 3
    host.available['1002']['reject_msg'] = '类目不支持'
    result = execute(host)
    assert result.error_code == 'PRODUCT_INELIGIBLE' and '类目不支持' in result.error_message
    assert not any(op == 'sd_update' for op, _ in host.calls)


def test_remove_last_product_is_explicitly_rejected():
    host = Host()
    result = execute(host, task('remove', activity_id='456', product_ids=['1001']))
    assert result.error_code == 'PREFLIGHT_REJECTED'
    assert '不能清空' in result.error_message
    assert not any(op in {'sd_check', 'sd_update'} for op, _ in host.calls)


def test_shark_block_and_deterministic_refusal_are_not_unknown():
    host = Host()
    host.corrupt = True
    host.shark_block = True
    result = execute(host)
    assert result.error_code == 'PREFLIGHT_REJECTED' and 'shark_type=block' in result.error_message
    host = Host()
    host.refusal_code = 520200021
    assert execute(host).error_code == 'PREFLIGHT_REJECTED'


def test_channel_and_activity_settings_are_carried_through():
    host = Host()
    original = host.marketing_request
    async def patched(session, operation, data):
        status, payload = await original(session, operation, data)
        if operation == 'sd_sku_list':
            payload['data'][0]['channel_id'] = '7'
            payload['data'][0]['channel_type'] = 2
        if operation == 'sd_detail':
            payload['data']['time_buy_activity_detail']['time_buy_extra_config']['order_expire_time'] = 3600
        return status, payload
    host.marketing_request = patched
    assert execute(host).status == ExecutionStatus.SUCCESS
    update = next(payload for op, payload in host.calls if op == 'sd_update')
    assert update['order_expire_time'] == '3600'
    goods = {item['product_id']: item for item in update['promotion_goods']}
    assert goods['1002']['channel_id'] == '7' and goods['1002']['channel_type'] == 2


@pytest.mark.parametrize('recovers', [True, False])
def test_processing_and_readback_timeout_never_release_as_preflight(monkeypatch, recovers):
    host = Host()
    monkeypatch.setattr(capability, '_RETRY_DELAYS', (0, 0))
    original = host.marketing_request
    reads = []

    async def request(session, operation, data):
        status, payload = await original(session, operation, data)
        if operation == 'sd_create':
            payload['data']['is_processing'] = True
        if operation == 'sd_detail':
            reads.append(data['activity_id'])
            if not recovers or len(reads) < 3:
                raise TimeoutError()
        return status, payload

    host.marketing_request = request
    result = execute(host, task('create', title='常驻直降', duration_days=365, discount_products=[
        {'product_id': '1003', 'skus': [{'sku_id': '2003', 'listing_price_fen': 2000,
                                         'activity_price_fen': 1900}]}]))
    assert reads == ['777'] * 3
    assert [op for op, _ in host.calls].count('sd_create') == 1
    if recovers:
        assert result.status == ExecutionStatus.SUCCESS and result.result['data']['activity_id'] == '777'
    else:
        assert result.error_code == 'MARKETING_RESULT_UNKNOWN' and '777' in result.error_message


def test_sd_update_committed_response_lost_only_recheck(monkeypatch):
    host = Host()
    original = host.marketing_request
    monkeypatch.setattr(capability, '_RETRY_DELAYS', (0, 0))

    async def request(session, operation, data):
        response = await original(session, operation, data)
        if operation == 'sd_update':
            raise TimeoutError()
        return response

    host.marketing_request = request
    assert execute(host).status == ExecutionStatus.SUCCESS
    assert [op for op, _ in host.calls].count('sd_update') == 1


@pytest.mark.parametrize('operation', ['add', 'remove'])
def test_processing_updates_do_not_release_when_readback_never_catches_up(monkeypatch, operation):
    host = Host()
    monkeypatch.setattr(capability, '_RETRY_DELAYS', (0, 0))
    if operation == 'remove':
        host.products.append(product_row('1002', [sku_row('2002', 1080, 980)]))
    before = deepcopy(host.products)
    original = host.marketing_request

    async def request(session, route, data):
        status, payload = await original(session, route, data)
        if route == 'sd_update':
            host.products = before
            payload['data']['is_processing'] = True
        return status, payload

    host.marketing_request = request
    result = execute(host, task('remove', activity_id='456', product_ids=['1002']) if operation == 'remove' else task())
    assert result.error_code == 'MARKETING_RESULT_UNKNOWN'
    calls = [op for op, _ in host.calls]
    assert calls.count('sd_update') == 1 and calls[-3:] == ['sd_detail'] * 3


def test_verify_discount_exact_sku_and_absence_do_not_submit():
    host = Host()
    add = task('verify', check_operation='add', activity_id='456', discount_products=[
        {'product_id': '1001', 'skus': [{'sku_id': '2001', 'listing_price_fen': 4694,
                                        'activity_price_fen': 4594}]}])
    assert execute(host, add).result['data']['discount_products'] == add.input['discount_products']
    add.input['discount_products'][0]['skus'][0]['activity_price_fen'] -= 1
    assert execute(host, add).error_code == 'ACTIVITY_MISMATCH'
    remove = task('verify', check_operation='remove', activity_id='456', product_ids=['1001'])
    assert execute(host, remove).error_code == 'ACTIVITY_MISMATCH'
    remove.input['product_ids'] = ['1002']
    assert execute(host, remove).result['data']['absent_product_ids'] == ['1002']
    host.products.clear()
    assert execute(host, remove).error_code == 'ACTIVITY_MISMATCH'
    assert [op for op, _ in host.calls] == ['sd_detail'] * 5


def test_created_discount_recheck_compares_sku_set_and_terms():
    host = Host()
    host.products = [product_row('1001', [sku_row('2001', 4694, 4594)])]
    original = host.marketing_request

    async def read(session, route, data):
        status, payload = await original(session, route, data)
        if route == 'sd_detail':
            payload['data']['time_buy_activity_detail']['time_buy_extra_config']['renew_switch_on'] = False
        return status, payload

    host.marketing_request = read
    check = task('verify', check_operation='create', claimed_at=BEGIN - 1, stopped_at=BEGIN + 3,
                 title='常驻直降', duration_days=30, discount_products=[
                     {'product_id': '1001', 'skus': [{'sku_id': '2001', 'listing_price_fen': 4694,
                                                      'activity_price_fen': 4594}]}])
    assert execute(host, check).result['data']['activity_id'] == '456'
    host.products[0]['activity_sku_list'].append(sku_row('2002', 2456, 2356))
    assert execute(host, check).error_code == 'ACTIVITY_MISMATCH'
    assert [op for op, _ in host.calls] == ['sd_list', 'sd_detail'] * 2
