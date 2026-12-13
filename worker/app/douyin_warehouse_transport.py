"""Fixed Douyin warehouse (product online/offline) endpoints.

Route shapes follow the 2026-12-13 pure-HTTP probe verbatim: base
``fxg.jinritemai.com/product/tproduct/``, ``_bid=ffa_goods``, ``appid=1``,
``channel_type="10"``, launchProduct without ``request_extra._aToken`` /
``__token`` / ``_lid``, batchOffline as a three-field form, signer
aid=4272/page_id=6241, referer ``/ffa/g/list``, ``x-tt-from-appid=ffa-goods``.
Capability code names a whitelisted route and supplies only whitelisted
fields; it can never assemble an arbitrary URL or body.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.rpa_session_bridge import LocalSession


_BASE = 'https://fxg.jinritemai.com/product/tproduct/'
_ROUTES = {
    'wh_list': ('GET', 'list'),
    'wh_count': ('GET', 'aggsProductCount'),
    'wh_can_online': ('POST', 'canOnline'),
    'wh_launch': ('POST', 'launchProduct'),
    'wh_guide': ('POST', 'product_guide'),
    'wh_offline': ('POST', 'batchOffline'),
}
# Writes whose transport failure may follow a platform-side commit.
_WRITES = {'wh_launch', 'wh_offline'}
_TABS = {'offline', 'onSale', 'all'}
_ID = re.compile(r'^[0-9]{1,32}$')
_OPERATION_ID = re.compile(r'^single_(online|offline)_[0-9]{10,16}_[0-9a-f-]{10,64}$')
_MAX_RESPONSE = 8 * 1024 * 1024


def _product_id(data: dict[str, Any]) -> str:
    value = data.get('product_id')
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError('invalid warehouse request')
    return value


def _operation_id(data: dict[str, Any], kind: str) -> str:
    value = data.get('operation_id')
    if not isinstance(value, str) or not _OPERATION_ID.fullmatch(value) \
            or not value.startswith(f'single_{kind}_'):
        raise ValueError('invalid warehouse request')
    return value


def _request_parts(operation: str, data: dict[str, Any]):
    """Return (query pairs, body bytes, content type) for one whitelisted route."""
    if operation == 'wh_list':
        if set(data) != {'product_id', 'tab'} or data['tab'] not in _TABS:
            raise ValueError('invalid warehouse request')
        pairs = [('page', '0'), ('pageSize', '20'), ('id_name_code', _product_id(data)),
                 ('tab', data['tab']), ('business_type', '4'),
                 ('not_for_sale_search_type', '1'), ('from_mng', '1')]
        pairs.append(('is_offline', '1') if data['tab'] == 'offline' else ('is_online', '1'))
        return pairs, b'', None
    if operation == 'wh_count':
        if data:
            raise ValueError('invalid warehouse request')
        return [], b'', None
    if operation == 'wh_can_online':
        if set(data) != {'product_id', 'operation_id'}:
            raise ValueError('invalid warehouse request')
        body = {'product_ids': [_product_id(data)], 'channel_type': '10',
                'operation_id': _operation_id(data, 'online')}
    elif operation == 'wh_launch':
        if set(data) != {'product_id', 'operation_id'}:
            raise ValueError('invalid warehouse request')
        # Pure-HTTP probe: no request_extra._aToken, no __token/_lid.
        body = {'product_id': _product_id(data), 'overwrite_pay_type': False,
                'channel_type': '10', 'operation_id': _operation_id(data, 'online')}
    elif operation == 'wh_guide':
        if set(data) != {'product_id'}:
            raise ValueError('invalid warehouse request')
        body = {'main_product_ids': [_product_id(data)]}
    elif operation == 'wh_offline':
        if set(data) != {'product_id', 'operation_id'}:
            raise ValueError('invalid warehouse request')
        form = [('product_ids[]', _product_id(data)), ('channel_type', '10'),
                ('operation_id', _operation_id(data, 'offline'))]
        return [], urlencode(form).encode('utf-8'), 'application/x-www-form-urlencoded'
    else:
        raise ValueError('invalid warehouse operation')
    return [], json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8'), \
        'application/json;charset=UTF-8'


async def exchange(session: LocalSession, signer, operation: str, data: dict[str, Any], *, transport=None):
    if operation not in _ROUTES or not isinstance(data, dict):
        raise ValueError('invalid warehouse operation')
    method, path = _ROUTES[operation]
    pairs, body, content_type = _request_parts(operation, data)
    target = _BASE + path
    jar = httpx.Cookies()
    for cookie in session.cookies:
        jar.set(cookie.name, cookie.value.get_secret_value(), domain=cookie.domain, path=cookie.path)
    cookie_header = httpx.Request(method, target, cookies=jar).headers.get('cookie', '')
    if not cookie_header:
        raise ValueError('session unavailable')
    parts: dict[str, list[str]] = {}
    for item in cookie_header.split(';'):
        key, sep, value = item.strip().partition('=')
        if sep and key in {'s_v_web_id', 'msToken', 'csrf_session_id'} and value:
            parts.setdefault(key, []).append(value)
    query = [('_bid', 'ffa_goods'), ('appid', '1'), ('_', str(int(time.time() * 1000)))] + pairs
    fp = set(parts.get('s_v_web_id', []))
    if len(fp) == 1:
        query.extend([('verifyFp', next(iter(fp))), ('fp', next(iter(fp)))])
    mt = set(parts.get('msToken', []))
    if len(mt) == 1:
        query.append(('msToken', next(iter(mt))))
    unsigned = httpx.URL(target, params=query)
    signature = await signer.sign_raw(unsigned.query.decode('ascii'), session.user_agent,
                                      body=body, aid=4272, page_id=6241)
    url = unsigned.copy_add_param('a_bogus', signature)
    headers = {'accept': 'application/json, text/plain, */*', 'user-agent': session.user_agent,
               'accept-language': 'zh-CN,zh;q=0.9', 'cookie': cookie_header,
               'referer': 'https://fxg.jinritemai.com/ffa/g/list',
               'x-tt-from-appid': 'ffa-goods', 'x-tt-from-end': 'PC',
               'x-tt-from-page': 'https://fxg.jinritemai.com/ffa/g/list'}
    if content_type:
        headers['content-type'] = content_type
        headers['origin'] = 'https://fxg.jinritemai.com'
    csrf = set(parts.get('csrf_session_id', []))
    if len(csrf) == 1:
        headers['x-secsdk-csrf-token'] = next(iter(csrf))
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False, trust_env=False,
                                     transport=transport) as client:
            async with client.stream(method, url, headers=headers,
                                     content=body if body else None) as response:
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
        # A write transport error may follow a platform-side commit; the
        # capability must read back before deciding, never blindly retry.
        raise RuntimeError('WAREHOUSE_RESULT_UNKNOWN' if operation in _WRITES
                           else 'PLATFORM_READ_FAILED') from None
