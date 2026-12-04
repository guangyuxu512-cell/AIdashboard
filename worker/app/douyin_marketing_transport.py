"""Fixed Douyin marketing endpoints using the local session and shared signer."""
from __future__ import annotations

import json
import re
import secrets
import time
from typing import Any

import httpx

from app.rpa_session_bridge import LocalSession
from app.shop_session_health import _check_identity


_BASE = 'https://fxg.jinritemai.com'
_ROUTES = {
    'list': ('GET', '/marketing/activity/v1/query_full_discount_activity'),
    'detail': ('GET', '/marketing/activity/v1/get_full_discount_activity'),
    'product': ('GET', '/marketing/activity/v1/query_product'),
    'check': ('POST', '/marketing/activity/v1/check_full_discount_activity'),
    'update': ('POST', '/marketing/activity/v1/update_full_discount_activity'),
}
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
    if operation == 'list' and set(data) == {'page', 'page_size'}:
        page, size = data['page'], data['page_size']
        if type(page) is int and type(size) is int and 1 <= page <= 100 and 1 <= size <= 100:
            return [('page', str(page)), ('pageSize', str(size)), ('activity_status', '0')]
    if operation == 'detail' and set(data) == {'activity_id'}:
        if isinstance(data['activity_id'], str) and _ID.fullmatch(data['activity_id']):
            return [('activity_id', data['activity_id'])]
    if operation == 'product' and set(data) == {'product_id', 'start_time', 'end_time'}:
        identifier = data['product_id']
        start, end = data['start_time'], data['end_time']
        if (isinstance(identifier, str) and _ID.fullmatch(identifier)
                and type(start) is int and type(end) is int and 0 <= start <= end):
            return [('product_id', identifier), ('page', '1'), ('pageSize', '10'),
                    ('start_time', str(start)), ('end_time', str(end))]
    raise ValueError('invalid marketing request')


async def exchange(session: LocalSession, signer, operation: str, data: dict[str, Any], *, transport=None):
    if operation not in _ROUTES or not isinstance(data, dict):
        raise ValueError('invalid marketing operation')
    method, path = _ROUTES[operation]
    if method == 'POST':
        if set(data) != {'full_discount_activity'} or not isinstance(data['full_discount_activity'], dict):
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
        raise RuntimeError('MARKETING_RESULT_UNKNOWN' if operation == 'update' else 'PLATFORM_READ_FAILED') from None
