"""Merchant warehouse products: read pages, put one product online/offline.

Online/offline follow the 2026-12-13 warehouse skill pack (pure-HTTP probe):
read back before writing, preflight (canOnline/product_guide), write once,
then list+aggs double readback. Delete is reserved and always rejected here;
its platform request has not been captured yet.

Skill 2.0.0 aligns with the Operations warehouse contract: the dispatch input
carries no sync_id, the success receipt is exactly
{kind, operation, platform_shop_id, product_id, data{product_id, outcome,
before_status, after_status}} with outcome applied/already, and failures
detected before the write use the Operations whitelist codes
(SESSION_INVALID, SHOP_MISMATCH, SIGNER_UNAVAILABLE, PLATFORM_READ_FAILED,
PRODUCT_NOT_FOUND, PRODUCT_INELIGIBLE, PREFLIGHT_REJECTED) so the product is
released; post-write uncertainty keeps WAREHOUSE_* codes and stays locked.
"""
import asyncio
from ipaddress import ip_address
import math
import re
import time
from typing import ClassVar, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid

from pydantic import Field, ValidationError, model_validator

from app.contracts import ExecutionResult, ExecutionStatus
from app.skills.sdk import BusinessSkillInput, SkillExecutionError, SkillResult


SKILL_ID = 'douyin.merchant_products'


class ProductPageInput(BusinessSkillInput):
    correlation_id: str = Field(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
    # Warehouse dispatches carry no sync_id; list dispatches still do.
    sync_id: str = Field(default='',
                         pattern=r'^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$')
    operation: str = Field(default='list', pattern=r'^(list|online|offline|delete)$')
    state: Literal['on_sale', 'offline', 'forbidden', 'draft'] = 'on_sale'
    page: int = Field(default=0, ge=0, le=100000, strict=True)
    page_size: int = Field(default=20, ge=1, le=100, strict=True)
    include_raw: bool = Field(default=False, strict=True)
    # Single-product warehouse actions (online/offline; delete is reserved).
    product_id: str = Field(default='', pattern=r'^([0-9]{1,32})?$')
    # Online audit wait: poll list+aggs until status=0, at most this long.
    audit_timeout_seconds: int = Field(default=1800, ge=0, le=7200, strict=True)
    poll_interval_seconds: int = Field(default=20, ge=0, le=300, strict=True)

    @model_validator(mode='after')
    def _operation_fields(self):
        if self.operation in ('online', 'offline', 'delete') and not self.product_id:
            raise ValueError('product_id is required for warehouse actions')
        if not self.sync_id:
            self.sync_id = self.correlation_id
        return self


INPUT_SCHEMA = ProductPageInput.model_json_schema(mode='validation')
_SENSITIVE = {'cookie', 'cookies', 'authorization', 'token', 'mstoken', 'a_bogus', 'session',
              'sessionid', 'verifyfp', 'fp', '_lid', '__token'}
_PRIVATE_KEYS = {'account', 'accounts', 'authorization', 'cookie', 'cookies', 'password', 'private', 'secret',
                 'session', 'sessionid', 'token', 'mstoken', 'abogus', 'verifyfp', 'fp', 'lid',
                 'apikey', 'accesskey', 'accesstoken', 'refreshtoken', 'loginidentifier',
                 'svwebid', 'bdticketguardclientdata', 'odintt', 'ttwid', 'csrf', 'csrftoken',
                 'xsrftoken', 'sidguard', 'passportauthstatus', 'signature',
                 'preferredverificationchannel', '登录账号', '登录密码', '店铺列表'}
_LOGIN_MESSAGES = {'未登录', '用户未登录', '请先登录', '请重新登录', '登录失效', '登录已失效',
                   '登录过期', '登录已过期', '登录状态失效', '登录状态已过期', '登录状态已失效'}


class MerchantSkillResult(SkillResult):
    # Product listings carry rich platform fields. Other skills retain the SDK's 64 KiB limit.
    max_result_bytes: ClassVar[int] = 9 * 1024 * 1024


def _is_private_key(key):
    normalized = re.sub(r'[^a-z0-9\u4e00-\u9fff]', '', str(key).lower())
    return (normalized in _PRIVATE_KEYS or any(part in normalized for part in
            ('cookie', 'token', 'password', 'secret', 'session', 'authorization',
             'credential', 'apikey', 'accesskey', 'abogus', 'verifyfp')))


def _safe_product_data(value, secrets=(), depth=0):
    """Retain business fields while keeping local login material off the wire."""
    if depth > 60:
        raise ValueError('merchant product nesting too deep')
    if isinstance(value, dict):
        return {str(key): _safe_product_data(child, secrets, depth + 1)
                for key, child in value.items() if not _is_private_key(key)}
    if isinstance(value, list):
        return [_safe_product_data(child, secrets, depth + 1) for child in value]
    if type(value) is int and abs(value) > 9_007_199_254_740_991:
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('invalid merchant numeric field')
    if isinstance(value, str):
        if any(secret in value for secret in secrets):
            return '[REDACTED]'
        try:
            parsed = urlsplit(value)
            if (parsed.scheme in ('http', 'https') or value.startswith('//')) and parsed.netloc:
                if parsed.username or parsed.password:
                    return '[REDACTED]'
                pairs = parse_qsl(parsed.query, keep_blank_values=True)
                if any(_is_private_key(key) for key, _ in pairs):
                    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                       urlencode([(key, val) for key, val in pairs if not _is_private_key(key)]),
                                       parsed.fragment))
        except ValueError:
            return '[REDACTED]'
    return value


def _public_url(value, *, platform_only=False):
    if not isinstance(value, str) or len(value) > 900:
        return None
    if value.startswith('//'):
        value = 'https:' + value
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower()
        if (parsed.scheme != 'https' or not host or parsed.username or parsed.password or parsed.fragment
                or (platform_only and parsed.port not in (None, 443))
                or any(key.lower() in _SENSITIVE for key, _ in parse_qsl(parsed.query, keep_blank_values=True))):
            return None
        try:
            ip_address(host)
            return None
        except ValueError:
            pass
        if host == 'localhost' or '.' not in host:
            return None
        if platform_only and not any(host == domain or host.endswith('.' + domain)
                                     for domain in ('jinritemai.com', 'douyin.com')):
            return None
        return value
    except (ValueError, TypeError):
        return None


def _project(payload, params, secrets=()):
    rows = payload.get('data')
    total = payload.get('total')
    if isinstance(total, str) and total.isascii() and total.isdecimal():
        total = int(total)
    if not isinstance(rows, list) or len(rows) > params.page_size or type(total) is not int or total < 0:
        raise ValueError('invalid merchant page')
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid merchant product')
        product_id = row.get('product_id')
        if type(product_id) is int:
            product_id = str(product_id)
        if not isinstance(product_id, str) or not re.fullmatch(r'[0-9]{1,32}', product_id) or product_id in seen:
            raise ValueError('invalid merchant product id')
        seen.add(product_id)
        safe_row = _safe_product_data(row, secrets) if params.include_raw else row
        name = safe_row.get('name')
        item = {'product_id': product_id, 'name': name[:256] if isinstance(name, str) else '',
                'image_url': _public_url(safe_row.get('img')),
                'product_url': _public_url(safe_row.get('product_url'), platform_only=True)}
        if params.include_raw:
            item['platform_data'] = safe_row
        items.append(item)
    return {'state': params.state, 'page': params.page, 'page_size': params.page_size,
            'total': total, 'items': items}


_SIGNER_CODES = {'SIGNER_UNAVAILABLE', 'SIGNER_AUTH_FAILED', 'SIGNER_INPUT_INVALID', 'SIGNER_UNCONFIGURED'}
_COUNT_KEYS = ('audit', 'draft', 'forbidden', 'onsale', 'sell_out_new', 'unpass', 'unpass_new')


def _login_expired(http_status, payload):
    message = payload.get('message', payload.get('msg')) if isinstance(payload, dict) else None
    normalized = re.sub(r'[\s，。！？、:：!,.；;]+', '', message) \
        if isinstance(message, str) and len(message) <= 120 else ''
    return http_status in (200, 401) and normalized in _LOGIN_MESSAGES


def _platform_detail(http_status, payload):
    if isinstance(payload, dict):
        return f" http={http_status} code={payload.get('code')} msg={str(payload.get('msg') or '')[:80]}"
    return f' http={http_status}'


async def _warehouse(host, session, route, data, *, kind='read'):
    """One whitelisted warehouse route; kind is read, preflight, write or readback.

    Returns the platform payload on code=0. A write whose outcome cannot be
    proven from the response raises WAREHOUSE_RESULT_UNKNOWN so the caller
    read-backs before deciding; it never retries the write itself.

    Error codes follow the Operations warehouse contract: failures proven to
    precede the write use whitelist codes (the backend releases the product);
    anything after the write was sent keeps a WAREHOUSE_* code (the backend
    locks the product as unknown). Signing happens before any request is
    sent, so signer failures are whitelist-safe even on the write route.
    """
    try:
        http_status, payload = await host.warehouse_request(session, route, data)
    except Exception as error:
        if getattr(error, 'code', None) in _SIGNER_CODES:
            raise SkillExecutionError('SIGNER_UNAVAILABLE', '签名服务暂不可用',
                                      retryable=True) from None
        if kind == 'write':
            raise SkillExecutionError('WAREHOUSE_RESULT_UNKNOWN',
                                      '仓库写请求结果不明，须回读判定') from None
        if kind == 'readback':
            raise SkillExecutionError('WAREHOUSE_READBACK_MISMATCH',
                                      '写后回读未完成，锁定该商品上报') from None
        raise SkillExecutionError('PLATFORM_READ_FAILED', '抖店仓库读取未完成', retryable=True) from None
    if _login_expired(http_status, payload):
        if kind == 'readback':
            raise SkillExecutionError('WAREHOUSE_RESULT_UNKNOWN',
                                      '写后回读时登录失效，结果不明，锁定该商品上报')
        # Warehouse path only; the list path keeps SHOP_SESSION_EXPIRED.
        raise SkillExecutionError('SESSION_INVALID', '店铺登录状态已失效')
    code = payload.get('code') if isinstance(payload, dict) else None
    if http_status == 200 and type(code) in (int, str) and str(code) == '0':
        return payload
    detail = _platform_detail(http_status, payload)
    if kind == 'write' and (http_status != 200 or not isinstance(payload, dict)):
        raise SkillExecutionError('WAREHOUSE_RESULT_UNKNOWN', '仓库写请求结果不明，须回读判定' + detail)
    if kind == 'preflight':
        raise SkillExecutionError('PREFLIGHT_REJECTED', '抖店仓库预检未通过' + detail)
    if kind == 'write':
        raise SkillExecutionError('WAREHOUSE_WRITE_REJECTED', '抖店拒绝了仓库写操作' + detail)
    if kind == 'readback':
        raise SkillExecutionError('WAREHOUSE_READBACK_MISMATCH',
                                  '写后回读返回无效，锁定该商品上报' + detail)
    raise SkillExecutionError('PLATFORM_READ_FAILED', '抖店仓库读取未完成' + detail, retryable=True)


def _status_of(row):
    value = row.get('status') if isinstance(row, dict) else None
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,3}', value):
        return int(value)
    return None


def _read_failure_code(kind):
    # A malformed pre-write read releases the product; a malformed post-write
    # readback must lock it instead.
    return 'WAREHOUSE_READBACK_MISMATCH' if kind == 'readback' else 'PLATFORM_READ_FAILED'


async def _warehouse_row(host, session, product_id, tab, *, kind='read'):
    payload = await _warehouse(host, session, 'wh_list', {'product_id': product_id, 'tab': tab},
                               kind=kind)
    rows = payload.get('data')
    if not isinstance(rows, list):
        raise SkillExecutionError(_read_failure_code(kind), '抖店仓库列表返回格式无效')
    for row in rows:
        if isinstance(row, dict) and str(row.get('product_id')) == product_id:
            return row
    return None


async def _warehouse_counts(host, session, *, kind='read'):
    payload = await _warehouse(host, session, 'wh_count', {}, kind=kind)
    data = payload.get('data')
    if not isinstance(data, dict):
        raise SkillExecutionError(_read_failure_code(kind), '抖店仓库计数返回格式无效')
    counts = {}
    for key in _COUNT_KEYS:
        value = data.get(key)
        if type(value) is int and value >= 0:
            counts[key] = value
        elif isinstance(value, str) and value.isdecimal():
            counts[key] = int(value)
        else:
            raise SkillExecutionError(_read_failure_code(kind), '抖店仓库计数返回格式无效')
    return counts


def _check_row_shop(row, platform_shop_id):
    shop_id = row.get('shop_id') if isinstance(row, dict) else None
    if shop_id is not None and str(shop_id) != str(platform_shop_id):
        raise SkillExecutionError('SHOP_MISMATCH', '商品不属于当前店铺，停下不写')


def _operation_id(kind):
    suffix = uuid.uuid4().hex
    return f'single_{kind}_{int(time.time() * 1000)}_{suffix[:13]}-{suffix[13:19]}-{suffix[19:31]}'


def _warehouse_data(params, outcome, before_status, after_status):
    # Exactly the Operations receipt shape; extra fields are rejected there.
    return {'product_id': params.product_id, 'outcome': outcome,
            'before_status': before_status, 'after_status': after_status}


async def _online(host, session, shop, params):
    product_id = params.product_id
    row = await _warehouse_row(host, session, product_id, 'all')
    if row is None:
        raise SkillExecutionError('PRODUCT_NOT_FOUND', '仓库里查不到该商品，不送审')
    _check_row_shop(row, shop.platform_shop_id)
    status_before = _status_of(row)
    if status_before == 0:
        # Idempotent: already on sale, report success without any write.
        return _warehouse_data(params, 'already', 0, 0)
    operations = {item.get('key') for item in row.get('operations') or [] if isinstance(item, dict)}
    if status_before != 1 or 'online' not in operations:
        raise SkillExecutionError(
            'PRODUCT_INELIGIBLE',
            f'商品当前状态不是可上架的已下架（status={status_before}），不重复送审')
    counts_before = await _warehouse_counts(host, session)
    operation_id = _operation_id('online')
    await _warehouse(host, session, 'wh_can_online',
                     {'product_id': product_id, 'operation_id': operation_id}, kind='preflight')
    try:
        await _warehouse(host, session, 'wh_launch',
                         {'product_id': product_id, 'operation_id': operation_id}, kind='write')
    except SkillExecutionError as error:
        if error.code not in ('WAREHOUSE_RESULT_UNKNOWN', 'WAREHOUSE_WRITE_REJECTED'):
            raise
        # Adjudicate by readback: audit/onsale evidence proves the submit
        # landed; anything else stays unknown/rejected, never resubmitted.
        row = await _warehouse_row(host, session, product_id, 'all', kind='readback')
        counts = await _warehouse_counts(host, session, kind='readback')
        landed = row is not None and (_status_of(row) == 0
                                      or counts['audit'] > counts_before['audit']
                                      or counts['onsale'] > counts_before['onsale'])
        if not landed:
            raise
    deadline = time.monotonic() + params.audit_timeout_seconds
    last_status, counts_after = status_before, counts_before
    while True:
        row = await _warehouse_row(host, session, product_id, 'all', kind='readback')
        counts_after = await _warehouse_counts(host, session, kind='readback')
        last_status = _status_of(row) if row is not None else None
        if last_status == 0:
            if counts_after['onsale'] < counts_before['onsale']:
                raise SkillExecutionError('WAREHOUSE_READBACK_MISMATCH',
                                          '商品已售卖中但售卖中计数回落，回读不一致')
            return _warehouse_data(params, 'applied', status_before, 0)
        if counts_after['unpass'] > counts_before['unpass']:
            raise SkillExecutionError('WAREHOUSE_AUDIT_REJECTED',
                                      '商品上架审核未通过，已停下上报，不自动重送')
        if time.monotonic() >= deadline:
            raise SkillExecutionError(
                'WAREHOUSE_AUDIT_TIMEOUT',
                f'送审后 {params.audit_timeout_seconds} 秒仍未进售卖中'
                f'（status={last_status}，audit={counts_after["audit"]}），不重复送审')
        await asyncio.sleep(min(params.poll_interval_seconds,
                                max(0.0, deadline - time.monotonic())))


async def _offline(host, session, shop, params):
    product_id = params.product_id
    row = await _warehouse_row(host, session, product_id, 'all')
    if row is None:
        raise SkillExecutionError('PRODUCT_NOT_FOUND', '仓库里查不到该商品，不下架')
    _check_row_shop(row, shop.platform_shop_id)
    status_before = _status_of(row)
    if status_before == 1:
        # Idempotent: already offline, report success without any write.
        return _warehouse_data(params, 'already', 1, 1)
    if status_before != 0:
        raise SkillExecutionError(
            'PRODUCT_INELIGIBLE',
            f'商品当前状态不是售卖中（status={status_before}），不下架')
    counts_before = await _warehouse_counts(host, session)
    await _warehouse(host, session, 'wh_guide', {'product_id': product_id}, kind='preflight')
    operation_id = _operation_id('offline')
    try:
        payload = await _warehouse(host, session, 'wh_offline',
                                   {'product_id': product_id, 'operation_id': operation_id},
                                   kind='write')
        items = payload.get('data')
        item = next((entry for entry in items if isinstance(entry, dict)
                     and str(entry.get('product_id')) == product_id), None) \
            if isinstance(items, list) else None
        if item is None:
            raise SkillExecutionError('WAREHOUSE_RESULT_UNKNOWN',
                                      '下架回包里没有该商品结果，须回读判定')
        if str(item.get('code')) != '0':
            raise SkillExecutionError(
                'WAREHOUSE_WRITE_REJECTED',
                f"抖店拒绝了下架 code={item.get('code')} msg={str(item.get('msg') or '')[:80]}")
    except SkillExecutionError as error:
        if error.code not in ('WAREHOUSE_RESULT_UNKNOWN', 'WAREHOUSE_WRITE_REJECTED'):
            raise
        row = await _warehouse_row(host, session, product_id, 'all', kind='readback')
        if row is None or _status_of(row) != 1:
            raise
    counts_after = counts_before
    for attempt in range(3):
        row = await _warehouse_row(host, session, product_id, 'offline', kind='readback')
        counts_after = await _warehouse_counts(host, session, kind='readback')
        if row is not None and _status_of(row) == 1:
            if counts_after['onsale'] > counts_before['onsale']:
                raise SkillExecutionError('WAREHOUSE_READBACK_MISMATCH',
                                          '商品已下架但售卖中计数上升，回读不一致')
            return _warehouse_data(params, 'applied', status_before, 1)
        if attempt < 2:
            await asyncio.sleep(params.poll_interval_seconds)
    raise SkillExecutionError('WAREHOUSE_READBACK_MISMATCH',
                              '下架后回读仍不是已下架，锁定该商品上报，不连环补操作')


async def _run(host, task, params):
    if task.result_delivery not in {'operations', 'operations_direct'}:
        raise SkillExecutionError('OPERATIONS_DELIVERY_REQUIRED', '运营中心结果通道尚不可用')
    if len(task.local_shops) != 1:
        raise SkillExecutionError('SKILL_INPUT_INVALID', '请选择一个本机店铺')
    shop = task.local_shops[0]
    if shop.platform != 'douyin' or not shop.platform_shop_id:
        raise SkillExecutionError('SKILL_INPUT_INVALID', '本机店铺映射无效')
    try:
        session = await host.read_session(shop.local_shop_id, shop.platform_shop_id)
    except Exception as error:
        code = getattr(error, 'code', 'RPA_SESSION_UNAVAILABLE')
        if params.operation in ('online', 'offline'):
            # Pre-write failure: whitelist codes release the product.
            code = 'SHOP_MISMATCH' if code == 'RPA_SHOP_IDENTITY_MISMATCH' else 'SESSION_INVALID'
        elif not isinstance(code, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{2,63}', code):
            code = 'RPA_SESSION_UNAVAILABLE'
        raise SkillExecutionError(code, '设备没有可用的本机店铺会话') from None
    if params.operation == 'online':
        return await _online(host, session, shop, params)
    if params.operation == 'offline':
        return await _offline(host, session, shop, params)
    try:
        http_status, payload = await host.read_merchant_product_page(
            session, state=params.state, page=params.page, page_size=params.page_size)
    except Exception as error:
        code = getattr(error, 'code', 'PLATFORM_REQUEST_FAILED')
        if code not in {'SIGNER_UNAVAILABLE', 'SIGNER_AUTH_FAILED', 'SIGNER_INPUT_INVALID', 'SIGNER_UNCONFIGURED'}:
            code = 'PLATFORM_REQUEST_FAILED'
        raise SkillExecutionError(code, '抖店商品读取未完成',
                                  retryable=code in {'SIGNER_UNAVAILABLE', 'PLATFORM_REQUEST_FAILED'}) from None
    if not isinstance(payload, dict):
        raise SkillExecutionError('PLATFORM_RESPONSE_INVALID', '抖店商品返回格式无效')
    code = payload.get('code')
    if http_status != 200 or code not in (0, '0') or type(code) not in (int, str):
        message = payload.get('message', payload.get('msg'))
        normalized = re.sub(r'[\s，。！？、:：!,.；;]+', '', message) if isinstance(message, str) and len(message) <= 120 else ''
        if http_status in (200, 401) and normalized in _LOGIN_MESSAGES:
            raise SkillExecutionError('SHOP_SESSION_EXPIRED', '店铺登录状态已失效')
        if http_status != 200:
            raise SkillExecutionError('PLATFORM_REQUEST_FAILED', '抖店商品读取未完成', retryable=True)
        raise SkillExecutionError('PLATFORM_BUSINESS_REJECTED', '抖店拒绝了商品读取')
    try:
        secrets = tuple({cookie.value.get_secret_value() for cookie in session.cookies
                         if len(cookie.value.get_secret_value()) >= 12}) if params.include_raw else ()
        data = _project(payload, params, secrets)
        result_type = MerchantSkillResult if params.include_raw else SkillResult
        return result_type(summary='抖店商品读取完成', data=data)
    except (ValueError, TypeError, RecursionError):
        raise SkillExecutionError('PLATFORM_RESPONSE_INVALID', '抖店商品返回格式无效') from None


async def execute(host, task):
    try:
        params = ProductPageInput.model_validate(task.input)
        if params.operation == 'delete':
            # Reserved: the delete request was never captured (skill pack §3.5),
            # so reject before any session/platform access, never guess a route.
            raise SkillExecutionError('WAREHOUSE_DELETE_NOT_ENABLED',
                                      '仓库删除尚未启用，不发删除请求')
        result = await _run(host, task, params)
        if params.operation in ('online', 'offline'):
            # Strict Operations receipt: exactly these five top-level fields.
            return ExecutionResult(status=ExecutionStatus.SUCCESS, result={
                'kind': SKILL_ID, 'operation': params.operation,
                'platform_shop_id': task.local_shops[0].platform_shop_id,
                'product_id': params.product_id, 'data': result})
        return ExecutionResult(status=ExecutionStatus.SUCCESS, result={
            'kind': SKILL_ID, 'operation': params.operation,
            'platform_shop_id': task.local_shops[0].platform_shop_id, 'data': result.model_dump(mode='json')})
    except ValidationError:
        return ExecutionResult(status=ExecutionStatus.FAILED, error_code='SKILL_INPUT_INVALID', error_message='商品读取参数无效')
    except SkillExecutionError as error:
        return ExecutionResult(status=ExecutionStatus.FAILED, error_code=error.code, error_message=error.message)
