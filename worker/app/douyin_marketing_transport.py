"""Fixed Douyin marketing endpoints using the local session and shared signer."""
from __future__ import annotations

import json
import re
import secrets
import time
import uuid
from typing import Any

import httpx

from app.rpa_session_bridge import LocalSession
from app.shop_session_health import _check_identity


_BASE = 'https://fxg.jinritemai.com'
_ROUTES = {
    'coupon_list': ('GET', '/marketing/coupons/v1/list'),
    'coupon_detail': ('GET', '/marketing/coupons/v1/shopcoupons/{id}'),
    'coupon_available': ('POST', '/marketing/activity/v1/query_available_product_v2'),
    'coupon_validate': ('POST', '/marketing/promotion/v1/check_promotion_validation'),
    'coupon_check': ('POST', '/marketing/coupons/v1/check'),
    'coupon_create': ('POST', '/marketing/coupons/v1/shopcoupons'),
    'coupon_append': ('POST', '/marketing/coupons/v1/shopcoupons/{id}'),
    'list': ('GET', '/marketing/activity/v1/query_full_discount_activity'),
    'detail': ('GET', '/marketing/activity/v1/get_full_discount_activity'),
    'product': ('GET', '/marketing/activity/v1/query_product'),
    'check': ('POST', '/marketing/activity/v1/check_full_discount_activity'),
    'update': ('POST', '/marketing/activity/v1/update_full_discount_activity'),
    'gift_list': ('GET', '/marketing/union_allowance/v1/list_record'),
    'gift_record': ('GET', '/marketing/union_allowance/v1/list_record'),
    'gift_detail': ('GET', '/marketing/union_allowance/v1/get_record_detail'),
    'gift_product': ('GET', '/marketing/union_allowance/v1/search_product'),
    'gift_check': ('POST', '/marketing/union_allowance/v1/check_deduction_create'),
    'gift_update': ('POST', '/marketing/union_allowance/v1/edit_apply'),
    'gift_template': ('GET', '/marketing/shop_smart_activity/v1/list_available_activity'),
    'gift_available': ('POST', '/marketing/activity/v1/query_available_product_v2'),
    'gift_validate': ('POST', '/marketing/promotion/v1/check_promotion_validation'),
    'gift_create': ('POST', '/marketing/union_allowance/v1/create_apply'),
    'sd_list': ('GET', '/marketing/promotion/v1/listFlashWithTimeLimit'),
    'sd_detail': ('GET', '/marketing/promotion/v1/get_time_buy_detail'),
    'sd_product': ('POST', '/marketing/activity/v1/query_available_product_v2'),
    'sd_sku_list': ('POST', '/marketing/promotion/v1/batch_query_sku_list_v2'),
    'sd_validate': ('POST', '/marketing/promotion/v1/check_promotion_validation'),
    'sd_price_check': ('POST', '/marketing/common/v1/activity_promotion_check'),
    'sd_check': ('POST', '/marketing/promotion/v1/checkFlashAndGoods'),
    'sd_create': ('POST', '/marketing/promotion/v1/createFlashAndGoods'),
    'sd_update': ('POST', '/marketing/promotion/v1/editFlashAndGoods'),
}
_SD_WRITES = {'coupon_create', 'coupon_append', 'update', 'gift_update', 'sd_create', 'sd_update', 'gift_create'}
# Newcomer-gift create routes use the allowance pages as Referer (captured
# 2026-12-16); existing gift list/add routes keep the moneyoff Referer.
_GIFT_CREATE_ROUTES = {'gift_template', 'gift_available', 'gift_validate', 'gift_create'}
_SD_BODY_KEYS = {'activity_type', 'business_code', 'shop_stype', 'title', 'begin_time', 'end_time',
                 'pre_begin_time', 'order_expire_time', 'promotion_goods', 'time_set_type', 'sold_out_type',
                 'limit_stock_type', 'config_scope', 'limit_num_type', 'user_limit_type',
                 'renew_switch_on', 'from_page', 'sync_create_activity_infos', 'stype',
                 'activity_id', 'campaign_id'}
_SD_TIME = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')
_MAX_REQUEST = 4 * 1024 * 1024
_MAX_RESPONSE = 8 * 1024 * 1024
_ID = re.compile(r'^[0-9]{1,32}$')


def _cookies(session: LocalSession) -> httpx.Cookies:
    jar = httpx.Cookies()
    for cookie in session.cookies:
        jar.set(cookie.name, cookie.value.get_secret_value(), domain=cookie.domain, path=cookie.path)
    return jar


async def verify_identity(session: LocalSession, expected_shop_id: str, *, transport=None) -> bool:
    if not _ID.fullmatch(expected_shop_id):
        raise ValueError('invalid shop')
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False, transport=transport) as client:
            result = await _check_identity(client, _cookies(session), session.user_agent, expected_shop_id, 'merchant')
        return result.status == 'valid'
    except (httpx.HTTPError, OSError, ValueError, TypeError):
        raise RuntimeError('PLATFORM_READ_FAILED') from None


def _pairs(operation: str, data: dict[str, Any]) -> list[tuple[str, str]]:
    if operation == 'coupon_detail' and not data:
        return []
    if operation in {'list', 'gift_list', 'coupon_list'} and set(data) == {'page', 'page_size'}:
        page, size = data['page'], data['page_size']
        if type(page) is int and type(size) is int and 1 <= page <= 100 and 1 <= size <= 100:
            if operation == 'coupon_list':
                # The platform requires an explicit all-types selector even for an unfiltered list.
                return [('page', str(page)), ('size', str(size)), ('favoured_type', '0')]
            if operation == 'gift_list':
                return [('page', str(page)), ('page_size', str(size))]
            return [('page', str(page)), ('pageSize', str(size)), ('activity_status', '0')]
    if operation == 'detail' and set(data) == {'activity_id'}:
        if isinstance(data['activity_id'], str) and _ID.fullmatch(data['activity_id']):
            return [('activity_id', data['activity_id'])]
    if operation == 'gift_detail' and set(data) == {'activity_id'}:
        if isinstance(data['activity_id'], str) and _ID.fullmatch(data['activity_id']):
            return [('apply_id', data['activity_id']), ('display_reject_goods', 'true')]
    if operation == 'gift_record' and set(data) == {'activity_id'}:
        if isinstance(data['activity_id'], str) and _ID.fullmatch(data['activity_id']):
            return [('apply_id', data['activity_id']), ('page', '1'), ('page_size', '10')]
    if operation == 'product' and set(data) == {'product_id', 'start_time', 'end_time'}:
        identifier = data['product_id']
        start, end = data['start_time'], data['end_time']
        if (isinstance(identifier, str) and _ID.fullmatch(identifier)
                and type(start) is int and type(end) is int and 0 <= start <= end):
            return [('product_id', identifier), ('page', '1'), ('pageSize', '10'),
                    ('start_time', str(start)), ('end_time', str(end))]
    if operation == 'sd_list' and set(data) == {'page', 'page_size'}:
        page, size = data['page'], data['page_size']
        if type(page) is int and type(size) is int and 1 <= page <= 100 and 1 <= size <= 100:
            return [('campaign_status', ''), ('shop_stype', ''), ('page', str(page)), ('pageSize', str(size))]
    if operation == 'sd_detail' and set(data) == {'activity_id'}:
        if isinstance(data['activity_id'], str) and _ID.fullmatch(data['activity_id']):
            return [('activity_id', data['activity_id']), ('filter_unable_product', '1'),
                    ('display_reject_goods', 'true')]
    if operation == 'gift_template' and not data:
        # Captured list-page request for the newcomer-gift template activity;
        # the [] array parameter is sent exactly as the page sends it.
        return [('page', '1'), ('page_size', '15'), ('shop_smart_activity_types[]', '21')]
    if operation == 'gift_product' and set(data) == {'product_id', 'activity_id', 'apply_id', 'start_time', 'end_time'}:
        identifier, activity, apply_id = data['product_id'], data['activity_id'], data['apply_id']
        start, end = data['start_time'], data['end_time']
        if (all(isinstance(value, str) and _ID.fullmatch(value) for value in (identifier, activity, apply_id))
                and type(start) is int and type(end) is int and 0 <= start <= end):
            return [('keyword', identifier), ('page', '1'), ('page_size', '10'), ('activity_id', activity),
                    ('activity_start_time', str(start)), ('activity_end_time', str(end)), ('apply_id', apply_id)]
    raise ValueError('invalid marketing request')


def _validate_sd_body(operation: str, data: dict[str, Any]) -> None:
    if not set(data) <= _SD_BODY_KEYS or data.get('business_code') != 'OrdinaryTimeBuy':
        raise ValueError('invalid marketing body')
    if operation == 'sd_check':
        if data.get('stype') != '7' or 'activity_type' in data:
            raise ValueError('invalid marketing body')
    elif data.get('activity_type') != '26':
        raise ValueError('invalid marketing body')
    if operation == 'sd_update':
        if not all(isinstance(data.get(key), str) and _ID.fullmatch(data[key])
                   for key in ('activity_id', 'campaign_id')):
            raise ValueError('invalid marketing body')
    if data.get('shop_stype') not in ('1', '2'):
        raise ValueError('invalid marketing body')
    for key in ('begin_time', 'end_time', 'pre_begin_time'):
        if not isinstance(data.get(key), str) or not _SD_TIME.fullmatch(data[key]):
            raise ValueError('invalid marketing body')
    if not isinstance(data.get('title'), str) or not 1 <= len(data['title']) <= 25:
        raise ValueError('invalid marketing body')
    goods = data.get('promotion_goods')
    if not isinstance(goods, list) or len(goods) > 5000:
        raise ValueError('invalid marketing body')
    price_key = 'shop_svalue' if data['shop_stype'] == '2' else 'price'
    for item in goods:
        if not isinstance(item, dict) or set(item) != {'cover', 'product_id', 'title', 'channel_id',
                                                       'channel_type', 'promotion_skus'}:
            raise ValueError('invalid marketing body')
        if not isinstance(item['product_id'], str) or not _ID.fullmatch(item['product_id']) \
                or not isinstance(item['cover'], str) or not isinstance(item['title'], str) \
                or not isinstance(item['promotion_skus'], list) or not item['promotion_skus']:
            raise ValueError('invalid marketing body')
        for sku in item['promotion_skus']:
            if not isinstance(sku, dict) or set(sku) != {price_key, 'id', 'camp_stock_num', 'user_limit'}:
                raise ValueError('invalid marketing body')
            if not all(isinstance(sku[key], str) and sku[key].isdigit()
                       for key in (price_key, 'camp_stock_num', 'user_limit')) \
                    or not _ID.fullmatch(sku['id']):
                raise ValueError('invalid marketing body')


def _sd_validate_body(data: dict[str, Any]) -> dict[str, Any]:
    """Build check_promotion_validation bodies exactly as captured (types 1 and 3)."""
    if set(data) != {'validate_type', 'start_time', 'end_time', 'campaign_id', 'products'}:
        raise ValueError('invalid marketing body')
    validate_type, start, end = data['validate_type'], data['start_time'], data['end_time']
    campaign, products = data['campaign_id'], data['products']
    if not (validate_type in (1, 3) and type(start) is int and type(end) is int and 0 <= start <= end
            and (campaign is None or (isinstance(campaign, str) and _ID.fullmatch(campaign)))
            and isinstance(products, list) and 1 <= len(products) <= 5000):
        raise ValueError('invalid marketing body')
    infos = []
    for product in products:
        if not isinstance(product, dict) or set(product) != {'product_id', 'channel_id', 'channel_type', 'skus'}:
            raise ValueError('invalid marketing body')
        if not (isinstance(product['product_id'], str) and _ID.fullmatch(product['product_id'])
                and isinstance(product['channel_id'], str) and product['channel_id'].isdigit()
                and type(product['channel_type']) is int and product['channel_type'] >= 0
                and isinstance(product['skus'], list) and product['skus']):
            raise ValueError('invalid marketing body')
        info = {'product_id': product['product_id'], 'channel_type': product['channel_type'],
                'channel_id': product['channel_id']}
        if validate_type == 3:
            sku_infos = []
            for sku in product['skus']:
                if not isinstance(sku, dict) or set(sku) != {'sku_id', 'discount_type', 'discount_value'}:
                    raise ValueError('invalid marketing body')
                if not (isinstance(sku['sku_id'], str) and _ID.fullmatch(sku['sku_id'])
                        and sku['discount_type'] in (2, 3)
                        and type(sku['discount_value']) is int and sku['discount_value'] >= 1):
                    raise ValueError('invalid marketing body')
                sku_infos.append({'sku_id': sku['sku_id'], 'discount_info': {
                    'discount_type': sku['discount_type'], 'discount_value': str(sku['discount_value'])}})
            info['sku_infos'] = sku_infos
        infos.append(info)
    body = {'validate_type': validate_type, 'participate_type': 1, 'activity_tool_type': 26,
            'start_time': start, 'end_time': end, 'product_infos': infos}
    if campaign is not None:
        body['current_activity_id'] = campaign
    return body


def _sd_price_check_body(data: dict[str, Any]) -> dict[str, Any]:
    """Build one activity_promotion_check body exactly as captured."""
    if set(data) != {'start_time', 'end_time', 'title', 'product_id', 'channel_id',
                     'channel_type', 'sku_id', 'activity_price_fen'}:
        raise ValueError('invalid marketing body')
    start, end, title = data['start_time'], data['end_time'], data['title']
    product_id, channel_id = data['product_id'], data['channel_id']
    channel_type, sku_id, price = data['channel_type'], data['sku_id'], data['activity_price_fen']
    if not (type(start) is int and type(end) is int and 0 <= start <= end
            and isinstance(title, str) and 1 <= len(title) <= 200
            and isinstance(product_id, str) and _ID.fullmatch(product_id)
            and isinstance(channel_id, str) and channel_id.isdigit()
            and type(channel_type) is int and channel_type >= 0
            and isinstance(sku_id, str) and _ID.fullmatch(sku_id)
            and type(price) is int and price >= 1):
        raise ValueError('invalid marketing body')
    return {'activity_code': 'OrdinaryTimeBuy', 'promotion_scope_type': 'sku',
            'promotion_subject_info': {'start_time': start, 'end_time': end,
                'ext_info': {'promotion_subject_name': title},
                'promotion_subject_item_info_list': [{
                    'promotion_subject_id': f'{product_id}_{channel_id}_{channel_type}_{sku_id}',
                    'discount_rule_list': [{'discount_level': 0, 'discount_info': {
                        'activity_price_discount': {'discount_type': 2, 'discount_value': price}}}]}]},
            'activity_promotion_check_scene': 'price_input_value_change',
            'promotion_check_dimension_option_list': [],
            'promotion_subject_target_data_option_list': ['general_final_price_info',
                                                          'lowest_final_price_info'],
            'source_end': 1}


def _gift_validate_body(data: dict[str, Any]) -> dict[str, Any]:
    """Build newcomer-gift check_promotion_validation bodies exactly as captured.

    Same endpoint as sd_validate but activity_tool_type=4: types 2/3 carry the
    per-product credit in fen, type 1 carries channel fields instead.
    """
    if set(data) != {'validate_type', 'start_time', 'end_time', 'gift_products'}:
        raise ValueError('invalid marketing body')
    validate_type, start, end = data['validate_type'], data['start_time'], data['end_time']
    products = data['gift_products']
    if not (validate_type in (1, 2, 3) and type(start) is int and type(end) is int and 0 <= start <= end
            and isinstance(products, list) and 1 <= len(products) <= 500):
        raise ValueError('invalid marketing body')
    infos = []
    for product in products:
        if not isinstance(product, dict) or set(product) != {'product_id', 'credit_fen'}:
            raise ValueError('invalid marketing body')
        if not (isinstance(product['product_id'], str) and _ID.fullmatch(product['product_id'])
                and type(product['credit_fen']) is int and product['credit_fen'] >= 100
                and product['credit_fen'] % 100 == 0):
            raise ValueError('invalid marketing body')
        if validate_type == 1:
            infos.append({'product_id': product['product_id'], 'channel_type': 0, 'channel_id': '0'})
        else:
            infos.append({'product_id': product['product_id'], 'credit': product['credit_fen']})
    if validate_type == 1:
        return {'validate_type': 1, 'participate_type': 1, 'activity_tool_type': 4,
                'start_time': start, 'end_time': end, 'product_infos': infos}
    return {'participate_type': 1, 'activity_tool_type': 4, 'activity_tool_discount_type': 1,
            'validate_type': validate_type, 'product_infos': infos,
            'start_time': start, 'end_time': end}


def _gift_available_body(data: dict[str, Any]) -> dict[str, Any]:
    """Build the captured product-picker search (activityToolType=4)."""
    if set(data) != {'product_ids', 'start_time', 'end_time'}:
        raise ValueError('invalid marketing body')
    product_ids, start, end = data['product_ids'], data['start_time'], data['end_time']
    if not (isinstance(product_ids, list) and 1 <= len(product_ids) <= 100
            and all(isinstance(item, str) and _ID.fullmatch(item) for item in product_ids)
            and len(set(product_ids)) == len(product_ids)
            and type(start) is int and type(end) is int and 0 <= start <= end):
        raise ValueError('invalid marketing body')
    return {'start_time': str(start), 'end_time': str(end), 'activityToolType': 4,
            'page': 1, 'pageSize': 50, 'product_str_list': product_ids}


def _validate_gift_create_body(operation: str, data: dict[str, Any]) -> None:
    """Strict shape for the captured create-form check/create bodies.

    Only the specified-products form was captured: participate_type=1,
    floating amount off (deduction_discount_type=0), no black-list products.
    """
    keys = {'activity_id', 'product_deductions', 'apply_name', 'activity_start_time',
            'activity_end_time', 'deduction_discount_type', 'create_source', 'participate_type'}
    if operation == 'gift_create':
        keys |= {'full_shop_black_products', 'renew_switch_on'}
    if set(data) != keys:
        raise ValueError('invalid marketing body')
    start, end = data['activity_start_time'], data['activity_end_time']
    if not (isinstance(data['activity_id'], str) and _ID.fullmatch(data['activity_id'])
            and isinstance(data['apply_name'], str) and 1 <= len(data['apply_name']) <= 25
            and type(start) is int and type(end) is int and 0 <= start <= end
            and data['deduction_discount_type'] == 0 and type(data['deduction_discount_type']) is int
            and data['create_source'] == 'marketing_tool_page_create'
            and data['participate_type'] == 1 and type(data['participate_type']) is int):
        raise ValueError('invalid marketing body')
    if operation == 'gift_create' and (data['full_shop_black_products'] != []
                                       or type(data['renew_switch_on']) is not bool):
        raise ValueError('invalid marketing body')
    deductions = data['product_deductions']
    if not isinstance(deductions, list) or not 1 <= len(deductions) <= 500:
        raise ValueError('invalid marketing body')
    seen = set()
    for item in deductions:
        if not isinstance(item, dict) or set(item) != {'name', 'img', 'product_id', 'shop_deduction_credit'}:
            raise ValueError('invalid marketing body')
        credit = item['shop_deduction_credit']
        if not (isinstance(item['name'], str) and item['name']
                and isinstance(item['img'], str) and item['img']
                and isinstance(item['product_id'], str) and _ID.fullmatch(item['product_id'])
                and item['product_id'] not in seen
                and type(credit) is int and credit >= 100 and credit % 100 == 0):
            raise ValueError('invalid marketing body')
        seen.add(item['product_id'])


def _coupon_post(operation, data):
    if operation == 'coupon_available':
        if data.get('activityToolType') != 7 or data.get('activitySubType') != {'coupon_sub_type': 1}:
            raise ValueError('invalid coupon lookup')
    elif operation == 'coupon_validate':
        if (data.get('activity_tool_type') != 7 or data.get('support_type') != 1
                or data.get('validate_type') not in (1, 2, 3)):
            raise ValueError('invalid coupon validation')
    else:
        keys = {'ignore', 'coupon_name', 'period_type', 'renew_switch_on', 'max_apply_times', 'goodsScope',
                'goods', 'favoured_type', 'discount', 'threshold', 'credit', 'start_apply_time', 'end_apply_time',
                'start_time', 'expire_time', 'valid_period', 'unlimited_user_apply_number', 'unlimited_stock',
                'total_amount', 'support_type', 'jump_type', 'channel', 'from_page', 'sync_create_activity_infos',
                'action', 'use_channel_products'}
        goods = data.get('goods')
        # Both append and cancellation share a URL. Only an append may reach it.
        append = operation == 'coupon_append' or (operation == 'coupon_check' and 'action' in data)
        if (set(data) - keys or (data.get('action') != 3 if append else 'action' in data)
                or data.get('support_type') != 1 or data.get('goodsScope') != 1 or data.get('channel') != 0
                or data.get('favoured_type') not in (41, 42, 43) or data.get('ignore') is not False
                or data.get('sync_create_activity_infos') != []
                or not isinstance(goods, list) or not goods
                or not all(isinstance(pid, str) and _ID.fullmatch(pid) for pid in goods)
                or len(goods) != len(set(goods))):
            raise ValueError('invalid product coupon')


async def exchange(session: LocalSession, signer, operation: str, data: dict[str, Any], *, transport=None):
    if operation not in _ROUTES or not isinstance(data, dict):
        raise ValueError('invalid marketing operation')
    method, path = _ROUTES[operation]
    if operation in {'coupon_detail', 'coupon_append'}:
        data = dict(data)
        key = data.pop('coupon_meta_id', None)
        if not isinstance(key, str) or not _ID.fullmatch(key):
            raise ValueError('invalid coupon id')
        path = path.format(id=key)
    if method == 'POST':
        if operation.startswith('coupon_'):
            _coupon_post(operation, data)
        elif operation == 'sd_product':
            if set(data) not in ({'start_time', 'end_time', 'page'},
                                 {'start_time', 'end_time', 'page', 'campaign_id'}):
                raise ValueError('invalid marketing body')
            start, end, page = data['start_time'], data['end_time'], data['page']
            campaign = data.get('campaign_id')
            if not (type(start) is int and type(end) is int and 0 <= start <= end
                    and type(page) is int and 1 <= page <= 100
                    and (campaign is None or (isinstance(campaign, str) and _ID.fullmatch(campaign)))):
                raise ValueError('invalid marketing body')
            data = {'start_time': str(start), 'end_time': str(end)}
            if campaign is not None:
                # Edit-mode product selection carries the campaign being edited.
                data['activity_id'] = campaign
            data.update({'activityToolType': 26, 'page': page, 'pageSize': 50,
                         'business_code': 'OrdinaryTimeBuy'})
        elif operation == 'sd_validate':
            data = _sd_validate_body(data)
        elif operation == 'sd_price_check':
            data = _sd_price_check_body(data)
        elif operation == 'sd_sku_list':
            if set(data) != {'product_ids', 'start_time', 'end_time'}:
                raise ValueError('invalid marketing body')
            product_ids, start, end = data['product_ids'], data['start_time'], data['end_time']
            if not (isinstance(product_ids, list) and 1 <= len(product_ids) <= 5000
                    and all(isinstance(item, str) and _ID.fullmatch(item) for item in product_ids)
                    and len(set(product_ids)) == len(product_ids)
                    and type(start) is int and type(end) is int and 0 <= start <= end):
                raise ValueError('invalid marketing body')
            data = {'channel_products': [{'product_id': item} for item in product_ids],
                    'limit_stock_type': 1, 'activity_tool_type': 26,
                    'business_code': 'OrdinaryTimeBuy',
                    'start_time': str(start), 'end_time': str(end)}
        elif operation in {'sd_check', 'sd_create', 'sd_update'}:
            _validate_sd_body(operation, data)
        elif operation == 'gift_validate':
            data = _gift_validate_body(data)
        elif operation == 'gift_available':
            data = _gift_available_body(data)
        elif operation == 'gift_create' or (operation == 'gift_check' and 'create_source' in data):
            # Create-form check carries the template activity_id and
            # create_source; the edit-form check below stays unchanged.
            _validate_gift_create_body(operation, data)
        elif operation in {'check', 'update'}:
            if set(data) != {'full_discount_activity'} or not isinstance(data['full_discount_activity'], dict):
                raise ValueError('invalid marketing body')
        else:
            common = {'product_deductions', 'apply_name', 'activity_start_time', 'activity_end_time',
                      'deduction_discount_type', 'participate_type', 'shop_deduction'}
            allowed = common | ({'activity_id'} if operation == 'gift_check' else {'apply_id', 'full_shop_black_products'})
            required = {'product_deductions', 'apply_name', 'activity_start_time', 'activity_end_time',
                        'deduction_discount_type', 'participate_type'} | ({'activity_id'} if operation == 'gift_check' else {'apply_id'})
            if not required <= set(data) <= allowed or not isinstance(data['product_deductions'], list):
                raise ValueError('invalid marketing body')
        body = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
        if len(body) > _MAX_REQUEST:
            raise ValueError('BODY_TOO_LARGE')
        pairs = []
    else:
        pairs, body = _pairs(operation, data), b''
    target = _BASE + path
    jar = _cookies(session)
    cookie = httpx.Request(method, target, cookies=jar).headers.get('cookie', '')
    if not cookie:
        raise ValueError('session unavailable')
    parts: dict[str, list[str]] = {}
    for item in cookie.split(';'):
        key, sep, value = item.strip().partition('=')
        if sep and key in {'s_v_web_id', 'msToken'} and value:
            parts.setdefault(key, []).append(value)
    fp = set(parts.get('s_v_web_id', []))
    if len(fp) != 1:
        raise ValueError('fingerprint unavailable')
    pairs.extend([('_bid', 'ecom_market_shop'), ('from_platform', 'pc'), ('appid', '1'),
                  ('_', str(int(time.time() * 1000))), ('s', str(100000 + secrets.randbelow(900000))),
                  ('verifyFp', next(iter(fp))), ('fp', next(iter(fp)))])
    mt = set(parts.get('msToken', []))
    if len(mt) == 1:
        pairs.append(('msToken', next(iter(mt))))
    unsigned = httpx.URL(target, params=pairs)
    # Large bodies cross a network hop; keep other existing signing timeouts.
    timeout = {'timeout_seconds': 60.0} if len(body) > 64 * 1024 else {}
    signature = await signer.sign_raw(unsigned.query.decode('ascii'), session.user_agent,
                                      body=body, aid=4272, page_id=6241, **timeout)
    url = unsigned.copy_add_param('a_bogus', signature)
    headers = {'accept': 'application/json, text/plain, */*', 'user-agent': session.user_agent,
               'cookie': cookie, 'referer': 'https://fxg.jinritemai.com/ffa/marketing/tools/moneyoff'}
    if operation.startswith('coupon_'):
        page = 'home' if operation == 'coupon_list' else 'detail'
        headers['referer'] = f'{_BASE}/ffa/marketing/coupon/{page}'
    elif operation.startswith('sd_'):
        headers['referer'] = 'https://fxg.jinritemai.com/ffa/marketing/tools/limitsales'
        headers['x-price-warning-uuid'] = str(uuid.uuid4())
    elif operation in _GIFT_CREATE_ROUTES or (operation == 'gift_check' and 'create_source' in data):
        page = 'home' if operation == 'gift_template' else 'create'
        headers['referer'] = f'https://fxg.jinritemai.com/ffa/marketing/union/allowance/{page}'
        headers['x-price-warning-uuid'] = str(uuid.uuid4())
    if method == 'POST':
        headers.update({'content-type': 'application/json;charset=UTF-8', 'origin': _BASE})
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False, transport=transport) as client:
            async with client.stream(method, url, headers=headers, content=body if body else None) as response:
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > _MAX_RESPONSE:
                        raise ValueError('response too large')
                try:
                    payload = json.loads(raw)
                except (ValueError, UnicodeError):
                    payload = None
                return response.status_code, payload
    except (httpx.HTTPError, OSError, ValueError):
        # An update transport error may follow a platform-side commit.
        raise RuntimeError('MARKETING_RESULT_UNKNOWN' if operation in _SD_WRITES else 'PLATFORM_READ_FAILED') from None
