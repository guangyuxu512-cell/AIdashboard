"""Manage discount, newcomer-gift and single-discount activities and their products."""
import asyncio
import hashlib
import json
import math
import re
import time
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.contracts import ExecutionResult, ExecutionStatus
from app.skills.sdk import BusinessSkillInput, SkillExecutionError


SKILL_ID = 'douyin.marketing'
ProductId = Annotated[str, Field(pattern=r'^[0-9]{1,32}$', strict=True)]


Positive = Annotated[int, Field(strict=True, gt=0)]


class CouponTerms(BaseModel):
    """Only the business terms of an ordinary, specified-product coupon."""
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)

    name: str = Field(min_length=1)
    kind: Literal['discount', 'threshold', 'instant']
    discountTenths: int | None = Field(default=None, ge=1, le=99)
    thresholdFen: Positive | None = None
    creditFen: Positive | None = None
    claimStart: Positive
    claimEnd: Positive
    useStart: Positive | None = None
    useEnd: Positive | None = None
    validPeriod: Positive | None = None
    totalAmount: Positive | None
    maxApplyTimes: Positive | None
    renewSwitchOn: bool = False

    @model_validator(mode='after')
    def consistent(self):
        supplied = (self.discountTenths is not None, self.thresholdFen is not None, self.creditFen is not None)
        if supplied != (self.kind == 'discount', self.kind == 'threshold', self.kind != 'discount'):
            raise ValueError('折扣券填折扣，满减券填门槛和减免，立减券只填减免')
        if self.claimStart >= self.claimEnd:
            raise ValueError('请核对领券时间')
        if self.validPeriod is None:
            if not self.useStart or not self.useEnd or self.useStart >= self.useEnd:
                raise ValueError('请核对用券时间')
        elif self.useStart is not None or self.useEnd is not None:
            raise ValueError('相对有效期与指定用券时间不能混用')
        return self


class GiftProduct(BaseModel):
    model_config = ConfigDict(extra='forbid')
    product_id: ProductId
    # The platform uses fen; keep the whole-yuan input exactly representable in JSON.
    amount_yuan: int = Field(ge=1, le=90071992547409, strict=True)


class SkuPrice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sku_id: ProductId
    listing_price_fen: int = Field(ge=2, le=9007199254740991, strict=True)
    activity_price_fen: int = Field(ge=1, le=9007199254740991, strict=True)

    @model_validator(mode='after')
    def discount_meets_platform_floor(self):
        # Ordinary price-cut promotions require at least 99折 and at least ¥1 off.
        if self.listing_price_fen - self.activity_price_fen < max(100, math.ceil(self.listing_price_fen / 100)):
            raise ValueError('discount below platform floor')
        return self


class DiscountProduct(BaseModel):
    model_config = ConfigDict(extra='forbid')
    product_id: ProductId
    skus: list[SkuPrice] = Field(min_length=1, max_length=200)

    @model_validator(mode='after')
    def distinct_skus(self):
        if len({item.sku_id for item in self.skus}) != len(self.skus):
            raise ValueError('duplicate skus')
        return self


class MarketingInput(BusinessSkillInput):
    correlation_id: str = Field(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
    operation: Literal['list', 'add', 'create', 'remove', 'verify']
    check_operation: Literal['add', 'create', 'remove'] | None = None
    preserved_sha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    claimed_at: int | None = Field(default=None, ge=1, strict=True)
    stopped_at: int | None = Field(default=None, ge=1, strict=True)
    promotion_type: Literal['full_discount', 'newcomer_gift', 'single_discount', 'product_coupon'] = 'full_discount'
    page: int = Field(default=1, ge=1, le=100, strict=True)
    page_size: int = Field(default=20, ge=1, le=100, strict=True)
    activity_id: ProductId | None = None
    discount_tenths: int | None = Field(default=None, ge=1, le=99, strict=True)
    coupon: CouponTerms | None = None
    product_ids: list[ProductId] = Field(default_factory=list)
    gift_products: list[GiftProduct] = Field(default_factory=list, max_length=50)
    discount_products: list[DiscountProduct] = Field(default_factory=list, max_length=50)
    title: str | None = Field(default=None, min_length=1, max_length=25)
    # Default depends on the promotion: single-discount 365 days, newcomer
    # gift 90 days (platform cap 180). Resolved in operation_fields.
    duration_days: int | None = Field(default=None, ge=1, le=365, strict=True)
    # Newcomer-gift create only: platform renew_switch_on, default off.
    renew_switch_on: bool = Field(default=False, strict=True)

    @field_validator('product_ids')
    @classmethod
    def distinct_products(cls, values):
        if len(values) != len(set(values)):
            raise ValueError('duplicate products')
        return values

    @model_validator(mode='after')
    def operation_fields(self):
        if self.operation == 'verify':
            if self.check_operation is None:
                raise ValueError('missing verification target')
            # Validate the requested facts under the normal price/amount rules.
            # Never switch this task to a write operation.
            fields = self.model_dump(exclude={'check_operation', 'claimed_at', 'stopped_at', 'preserved_sha256'})
            if self.check_operation == 'create':
                if not self.claimed_at or not self.stopped_at or self.claimed_at > self.stopped_at:
                    raise ValueError('missing original execution window')
                fields['activity_id'] = None
            target = MarketingInput.model_validate({**fields, 'operation': self.check_operation})
            self.duration_days = target.duration_days
            return self
        if self.check_operation or self.claimed_at is not None or self.stopped_at is not None or self.preserved_sha256:
            raise ValueError('unexpected verification fields')
        if self.promotion_type == 'product_coupon':
            if (self.gift_products or self.discount_products or self.discount_tenths is not None
                    or self.renew_switch_on or self.duration_days is not None or self.title is not None):
                raise ValueError('商品券只接受商品券参数')
            if self.operation == 'list':
                if self.coupon or self.product_ids:
                    raise ValueError('查询商品券不接受写入参数')
            elif self.operation == 'create':
                if not self.coupon or not self.product_ids or self.activity_id:
                    raise ValueError('新建商品券需要券规则和商品')
            elif self.operation != 'add' or not self.product_ids or not self.activity_id or self.coupon:
                raise ValueError('追加只需券编号和商品，沿用原券规则')
            return self
        if self.coupon is not None or len(self.product_ids) > 50:
            raise ValueError('请核对活动参数')
        if self.promotion_type == 'single_discount':
            self._single_discount_fields()
        elif self.operation == 'create' and self.promotion_type == 'newcomer_gift':
            self._gift_create_fields()
        elif self.operation in ('create', 'remove'):
            raise ValueError('operation requires single discount')
        elif self.operation == 'list':
            if (self.discount_tenths is not None or self.product_ids or self.gift_products or self.discount_products
                    or self.title is not None or self.duration_days is not None or self.renew_switch_on
                    or (self.promotion_type == 'full_discount' and self.activity_id is not None)):
                raise ValueError('unexpected list parameters')
        elif self.promotion_type == 'full_discount':
            if self.activity_id is None or self.discount_tenths is None or not self.product_ids or self.gift_products:
                raise ValueError('missing add parameters')
        elif (self.activity_id is None or self.discount_tenths is not None or self.product_ids or not self.gift_products
              or len({item.product_id for item in self.gift_products}) != len(self.gift_products)):
            raise ValueError('invalid newcomer gift parameters')
        if self.promotion_type != 'single_discount' and self.operation == 'add' and (
                self.discount_products or self.title is not None or self.duration_days is not None
                or self.renew_switch_on):
            raise ValueError('unexpected single-discount parameters')
        return self

    def _gift_create_fields(self):
        if (self.activity_id is not None or self.discount_tenths is not None or self.product_ids
                or self.discount_products or not self.gift_products or self.title is None
                or len({item.product_id for item in self.gift_products}) != len(self.gift_products)):
            raise ValueError('missing gift create parameters')
        if self.page != 1 or self.page_size != 20:
            raise ValueError('write operations do not accept paging')
        if self.duration_days is None:
            self.duration_days = 90
        elif self.duration_days > 180:
            raise ValueError('gift duration exceeds 180 days')

    def _single_discount_fields(self):
        if self.discount_tenths is not None or self.gift_products or self.renew_switch_on:
            raise ValueError('unexpected discount parameters')
        if self.operation == 'list':
            if self.discount_products or self.product_ids or self.title is not None or self.duration_days is not None:
                raise ValueError('unexpected list parameters')
            return
        if self.page != 1 or self.page_size != 20:
            raise ValueError('write operations do not accept paging')
        if self.operation == 'create':
            if self.activity_id is not None or not self.discount_products or self.product_ids or self.title is None:
                raise ValueError('missing create parameters')
            if self.duration_days is None:
                self.duration_days = 365
        elif self.operation == 'add':
            if self.activity_id is None or not self.discount_products or self.product_ids or self.title is not None \
                    or self.duration_days is not None:
                raise ValueError('missing add parameters')
        elif self.activity_id is None or not self.product_ids or self.discount_products \
                or self.title is not None or self.duration_days is not None:
            raise ValueError('missing remove parameters')
        if len({item.product_id for item in self.discount_products}) != len(self.discount_products):
            raise ValueError('duplicate products')


INPUT_SCHEMA = MarketingInput.model_json_schema(mode='validation')
_PROJECTED = ('product_id', 'name', 'img', 'stock_num', 'max_price', 'min_price', 'channel_id', 'channel_type')
_STABLE = ('activity_id', 'activity_type', 'activity_name', 'start_time', 'end_time', 'discount_type',
           'enable_use_coupon', 'discounts')
_SD_WRITES = {'coupon_create', 'coupon_append', 'sd_create', 'sd_update', 'gift_create'}
_WRITES = _SD_WRITES | {'update', 'gift_update'}
_RETRY_DELAYS = (1, 3)
_SD_PREFLIGHT = {'coupon_check', 'coupon_validate', 'sd_check', 'sd_validate', 'sd_price_check', 'gift_validate'}
# Platform refusals that prove the write was not committed (begin time locked,
# empty goods list). Any other write failure stays result-unknown.
_SD_DETERMINISTIC_REFUSALS = {'520200021', '520100001'}
_SD_TZ = ZoneInfo('Asia/Shanghai')
_SD_CHECK_KEYS = ('price_warning', 'activity_product_check_res', 'gift_product_check_res',
                  'campaign_check_res', 'channel_product_checkRes', 'price_check_res')


def _fail(code: str, message='店铺营销操作未完成'):
    raise SkillExecutionError(code, message)


def _number(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,20}', value):
        return int(value)
    return None


def _id(value):
    value = str(value) if type(value) is int else value
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,32}', value):
        raise ValueError('invalid identifier')
    return value


async def _request(host, local_session, operation, data):
    # Signed capabilities are standalone files. Never repeat a mutation here.
    write = operation in _WRITES
    delays = () if write else _RETRY_DELAYS
    for attempt in range(len(delays) + 1):
        try:
            status, payload = await host.marketing_request(local_session, operation, data)
        except Exception as error:
            code = getattr(error, 'code', None)
            transient = (code == 'SIGNER_UNAVAILABLE' or isinstance(error, OSError)
                         or str(error) == 'PLATFORM_READ_FAILED')
            if transient and attempt < len(delays):
                await asyncio.sleep(delays[attempt])
                continue
            if code in {'SIGNER_UNAVAILABLE', 'SIGNER_AUTH_FAILED', 'SIGNER_INPUT_INVALID', 'SIGNER_UNCONFIGURED'}:
                _fail('SIGNER_UNAVAILABLE', '签名服务暂不可用')
            if isinstance(error, ValueError) and str(error) == 'BODY_TOO_LARGE':
                _fail('BODY_TOO_LARGE', '活动商品过多，签名正文超过上限')
            _fail('MARKETING_RESULT_UNKNOWN' if write else 'PLATFORM_READ_FAILED')
        if status not in (408, 500, 502, 503, 504) or attempt == len(delays):
            break
        await asyncio.sleep(delays[attempt])
    if (status != 200 or not isinstance(payload, dict) or type(payload.get('code')) not in (int, str)
            or str(payload.get('code')) != '0'):
        detail = ''
        if isinstance(payload, dict):
            detail = f" http={status} code={payload.get('code')} msg={str(payload.get('msg') or '')[:80]}"
        if status == 200 and operation in _SD_WRITES and isinstance(payload, dict) \
                and str(payload.get('code')) in _SD_DETERMINISTIC_REFUSALS:
            _fail('PREFLIGHT_REJECTED', '平台拒绝本次写入' + detail)
        _fail('MARKETING_RESULT_UNKNOWN' if write
              else 'PREFLIGHT_REJECTED' if operation in {'check', 'gift_check'} | _SD_PREFLIGHT
              else 'PLATFORM_READ_FAILED',
              '店铺营销操作未完成' + detail)
    if operation == 'coupon_list':
        return payload.get('data'), _number(payload.get('total'))
    return payload.get('data')


async def _update_once(host, session, operation, payload):
    # The activity id is already known. A lost response can still be resolved
    # by reading it back and comparing the entire intended change.
    try:
        return await _request(host, session, operation, payload)
    except SkillExecutionError as error:
        if error.code != 'MARKETING_RESULT_UNKNOWN':
            raise
        return None


async def _confirm(verify, activity_id, written=None, *, preservation=None):
    # A processing acknowledgement is not proof of refusal. Only an explicit
    # block without a pending write can be treated as deterministic.
    if isinstance(written, dict) and written.get('is_processing') is not True:
        shark = written.get('shark_result')
        if isinstance(shark, dict) and shark.get('shark_type') == 'block':
            _fail('PREFLIGHT_REJECTED', '平台拒绝更新：shark_type=block')
    for delay in (0, *_RETRY_DELAYS):
        if delay:
            await asyncio.sleep(delay)
        try:
            return await verify()
        except SkillExecutionError as error:
            # Transport retries have their own bounded budget in _request.
            if error.code not in {'ACTIVITY_MISMATCH', 'ACTIVITY_NOT_FOUND', 'MARKETING_RESULT_UNKNOWN'}:
                break
        except (KeyError, TypeError, ValueError):
            break
    # The failure envelope of older Operations releases permits no result.
    suffix = f' [v1:{_preserved_digest(*preservation)}]' if preservation else ''
    _fail('MARKETING_RESULT_UNKNOWN', f'活动 {activity_id} 的提交结果待核实，不重复提交{suffix}')


# Coupon terms use the same units on both sides of the signed task.
_COUPON_TYPES = {'discount': (41, 4), 'threshold': (43, 3), 'instant': (42, 1)}


def _coupon_kind(row):
    if _number(row.get('support_type')) == 1 and _number(row.get('channel')) == 0:
        return next((key for key, (code, _) in _COUPON_TYPES.items()
                     if code == _number(row.get('favoured_type'))), None)


def _coupon_terms(row):
    kind = _coupon_kind(row)
    if not kind:
        _fail('ACTIVITY_MISMATCH', '该券不是普通指定商品券')
    relative = _number(row['period_type']) == 2
    if _number(row['period_type']) not in (1, 2):
        _fail('ACTIVITY_MISMATCH', '无法核实用券时间')
    for key in ('unlimited_stock', 'unlimited_user_apply_number'):
        if not isinstance(row[key], bool):
            raise ValueError('invalid stock rule')
    return CouponTerms(
        name=row['coupon_name'], kind=kind, claimStart=_number(row['start_apply_time']),
        claimEnd=_number(row['end_apply_time']), renewSwitchOn=row['renew_result']['renew_switch_on'],
        useStart=None if relative else _number(row['start_time']),
        useEnd=None if relative else _number(row['expire_time']),
        validPeriod=_number(row['valid_period']) if relative else None,
        totalAmount=None if row['unlimited_stock'] else int(row['total_amount']),
        maxApplyTimes=None if row['unlimited_user_apply_number'] else int(row['max_apply_times']),
        discountTenths=_number(row['discount']) if kind == 'discount' else None,
        thresholdFen=_number(row['threshold']) if kind == 'threshold' else None,
        creditFen=_number(row['credit']) if kind != 'discount' else None)


async def _coupon_detail(host, session, key, shop_id):
    row = await _request(host, session, 'coupon_detail', {'coupon_meta_id': key})
    try:
        if _id(row['shop_id']) != shop_id:
            _fail('SHOP_MISMATCH')
        if _id(row['coupon_meta_id']) != key:
            _fail('ACTIVITY_MISMATCH')
        goods = row['goods']
        ids = {_id(item['product_id']) for item in goods}
        if len(ids) != len(goods) or _number(row['status']) is None:
            raise ValueError('incomplete detail')
        return _coupon_terms(row), ids, row
    except (KeyError, TypeError, ValueError, AttributeError):
        _fail('PLATFORM_READ_FAILED', '券详情不完整，无法核实原规则与商品')


async def _coupon_list(host, session, params, shop_id):
    start = (params.page - 1) * params.page_size
    if params.activity_id:
        terms, ids, row = await _coupon_detail(host, session, params.activity_id, shop_id)
        subset = sorted(ids)[start:start + params.page_size]
        return dict(activity_id=params.activity_id, coupon=terms.model_dump(), activity_status=int(row['status']),
                    items=subset, total=len(ids), page=params.page, page_size=params.page_size)
    rows, total = await _request(host, session, 'coupon_list', {'page': params.page, 'page_size': params.page_size})
    if not isinstance(rows, list) or total is None:
        _fail('PLATFORM_READ_FAILED')
    # The platform paginates all coupons. Never report goods_count as the actual membership.
    try:
        items = [dict(activity_id=_id(row['coupon_meta_id']), name=row['coupon_name'],
                      activity_status=int(row['status']), kind=_coupon_kind(row))
                 for row in rows if _coupon_kind(row)]
    except (KeyError, TypeError, ValueError, AttributeError):
        _fail('PLATFORM_READ_FAILED')
    return dict(page=params.page, page_size=params.page_size, items=items, total=total)


def _coupon_payload(terms, ids, original):
    params = dict(ignore=False, coupon_name=terms.name, goodsScope=1, goods=ids, channel=0,
                  start_apply_time=terms.claimStart, end_apply_time=terms.claimEnd,
                  favoured_type=_COUPON_TYPES[terms.kind][0], support_type=1,
                  renew_switch_on=terms.renewSwitchOn, unlimited_stock=terms.totalAmount is None,
                  unlimited_user_apply_number=terms.maxApplyTimes is None,
                  total_amount=terms.totalAmount or original.get('total_amount', 0),
                  max_apply_times=terms.maxApplyTimes or original.get('max_apply_times', 0),
                  jump_type=2 if len(ids) == 1 else 4, from_page='marketing_tool_page_create',
                  sync_create_activity_infos=[])
    if terms.validPeriod is None:
        params.update(period_type=1, start_time=terms.useStart, expire_time=terms.useEnd)
    else:
        params.update(period_type=2, valid_period=terms.validPeriod)
    if original:
        params.update(action=3, use_channel_products=original['use_channel_products'])
    for key, value in (('discount', terms.discountTenths), ('threshold', terms.thresholdFen),
                       ('credit', terms.creditFen)):
        if value is not None:
            params[key] = value
    return params


async def _coupon_check(host, session, terms, body, original):
    amounts = {k: body[k] for k in ('discount', 'credit', 'threshold') if k in body}
    window = dict(start_time=terms.claimStart, end_time=terms.claimEnd,
                  activity_tool_discount_type=_COUPON_TYPES[terms.kind][1])
    base = dict(window, activity_tool_type=7, participate_type=1, support_type=1)

    async def validate(level, products=None):
        query = dict(base, validate_type=level)
        if products:
            query['product_infos'] = products
        if level != 1:
            query.update(amounts)
        if level == 3:
            period = dict(coupon_validity_type=body['period_type'])
            if terms.validPeriod is None:
                period.update(use_start_time=terms.useStart, use_end_time=terms.useEnd)
            else:
                period.update(valid_period=terms.validPeriod)
            query['coupon_price_governance_param'] = period
        result = await _request(host, session, 'coupon_validate', query)
        if not isinstance(result, dict) or 'activity_check_info' not in result:
            _fail('PLATFORM_READ_FAILED')
        if result['activity_check_info'] not in (None, {}, []):
            _fail('PREFLIGHT_REJECTED', '商品券平台校验未通过')

    await validate(2)
    entries = []
    lookup = dict(window, **amounts, page=1, pageSize=50, activityToolType=7, activitySubType={'coupon_sub_type': 1})
    if original:
        key = _id(original['coupon_meta_id'])
        lookup.update(activity_id=key, campaign_id=key, is_large_activity=False)
    for pid in body['goods']:
        rows = await _request(host, session, 'coupon_available', dict(lookup, product_id=pid))
        if not isinstance(rows, list):
            _fail('PLATFORM_READ_FAILED')
        row = next((r for r in rows if isinstance(r, dict) and str(r.get('product_id')) == pid), None)
        if not row or not _sd_flag(row.get('allow')):
            _fail('PRODUCT_INELIGIBLE', f'平台未允许商品 {pid} 参加该券')
        entries.append(dict(product_id=pid, channel_type=int(row['channel_type']), channel_id=_id(row['channel_id'])))
    for level in (1, 2, 3):
        await validate(level, entries)
    checked = await _request(host, session, 'coupon_check', body)
    if not isinstance(checked, dict) or any(checked.get(k) not in (None, {}, []) for k in _SD_CHECK_KEYS):
        _fail('PREFLIGHT_REJECTED', '平台商品券校验未通过')


async def _coupon_verify(host, session, params, shop_id):
    key = params.activity_id
    if not key:
        # An explicit claim window need not match the execution time. Never attribute
        # a pre-existing coupon to a timed-out creation by matching its name alone.
        _fail('MARKETING_RESULT_UNKNOWN', '未取得券编号，需核实原请求')
    detail = await _coupon_detail(host, session, key, shop_id)
    terms, ids, row = detail
    result = dict(correlation_id=params.correlation_id, check_operation=params.check_operation,
                  promotion_type=params.promotion_type, activity_id=key, product_ids=params.product_ids)
    if int(row['status']) == 2 or not ids.issuperset(params.product_ids):
        _fail('ACTIVITY_MISMATCH')
    if params.check_operation == 'create':
        if terms != params.coupon or ids != set(params.product_ids):
            _fail('ACTIVITY_MISMATCH')
        result['coupon'] = terms.model_dump()
    else:
        digest = _preserved_digest(params, detail)
        if digest != params.preserved_sha256:
            _fail('ACTIVITY_MISMATCH')
        result['preserved_sha256'] = digest
    return result


async def _coupon(host, session, params, shop_id):
    if params.operation == 'list':
        return await _coupon_list(host, session, params, shop_id)
    if params.operation == 'verify':
        return await _coupon_verify(host, session, params, shop_id)
    key = params.activity_id
    requested = params.product_ids
    before = await _coupon_detail(host, session, key, shop_id) if key else None
    terms, ids, original = before or (params.coupon, set(), {})
    if original and int(original['status']) == 2:
        _fail('ACTIVITY_MISMATCH', '商品券已作废')
    added = [pid for pid in requested if pid not in ids]
    already = [pid for pid in requested if pid in ids]

    def receipt():
        return dict(activity_id=key, coupon=terms.model_dump(), requested_product_ids=requested,
                    added_product_ids=added, already_product_ids=already, before_count=len(ids),
                    after_count=len(ids) + len(added), preserved_originals=True)

    if not added:
        return receipt()
    try:
        body = _coupon_payload(terms, added, original)
        await _coupon_check(host, session, terms, body, original)
    except (KeyError, TypeError, ValueError):
        _fail('PLATFORM_READ_FAILED', '无法核实平台商品券校验信息')
    if before:
        # Eligibility checks may span several requests. Do not overwrite a concurrent edit.
        current = await _coupon_detail(host, session, key, shop_id)
        if current[:2] != before[:2] or int(current[2]['status']) == 2:
            _fail('ACTIVITY_MISMATCH', '券规则或商品已经变化，请重新查询')
        written = await _update_once(host, session, 'coupon_append', dict(body, coupon_meta_id=key))
    else:
        written = await _request(host, session, 'coupon_create', body)
        try:
            key = _id(written['coupon_meta_id'])
        except (KeyError, TypeError, ValueError):
            _fail('MARKETING_RESULT_UNKNOWN', '创建回执未取得券编号，先核对列表，不重复提交')

    async def verify():
        after, products, row = await _coupon_detail(host, session, key, shop_id)
        if after != terms or products != ids.union(added) or int(row['status']) == 2:
            _fail('ACTIVITY_MISMATCH')
        return receipt()

    return await _confirm(verify, key, written, preservation=(params, before) if before else None)


async def _activity(host, local_session, activity_id):
    data = await _request(host, local_session, 'detail', {'activity_id': activity_id})
    if not isinstance(data, dict):
        _fail('PLATFORM_READ_FAILED')
    activity = data.get('full_discount_activity', data.get('activity', data))
    if not isinstance(activity, dict) or not isinstance(activity.get('activity_products'), list):
        _fail('PLATFORM_READ_FAILED')
    try:
        if _id(activity.get('activity_id')) != activity_id:
            _fail('ACTIVITY_MISMATCH')
        ids = [_id(item.get('product_id')) for item in activity['activity_products'] if isinstance(item, dict)]
        if len(ids) != len(activity['activity_products']) or len(ids) != len(set(ids)):
            raise ValueError('invalid activity products')
    except (ValueError, TypeError):
        _fail('PLATFORM_READ_FAILED')
    return activity


def _rule(activity, expected):
    discounts = activity.get('discounts')
    if (_number(activity.get('activity_type')) != 2 or _number(activity.get('discount_type')) != 1
            or not isinstance(discounts, list) or len(discounts) != 1 or not isinstance(discounts[0], dict)):
        _fail('ACTIVITY_MISMATCH', '活动不是指定的单一折扣')
    rule = discounts[0]
    if (_number(rule.get('discount')) != expected or _number(rule.get('condition_type')) != 1
            or _number(rule.get('condition_value')) != 1 or _number(rule.get('discount_type')) != 1):
        _fail('ACTIVITY_MISMATCH', '活动折扣与请求不一致')


def _same_rules(first, second):
    return all(first.get(key) == second.get(key) for key in _STABLE)


def _rows(activity):
    return {_id(item['product_id']): item for item in activity['activity_products']}


async def _list(host, session, params):
    data = await _request(host, session, 'list', {'page': params.page, 'page_size': params.page_size})
    if not isinstance(data, dict) or not isinstance(data.get('data'), list):
        _fail('PLATFORM_READ_FAILED')
    rows, total = data['data'], _number(data.get('total'))
    if len(rows) > params.page_size or total is None or total < len(rows):
        _fail('PLATFORM_READ_FAILED')
    items = []
    try:
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError
            identifier = _id(row.get('activity_id'))
            name = row.get('activity_name')
            start, end, status = (_number(row.get('start_time')), _number(row.get('end_time')),
                                  _number(row.get('activity_status')))
            if not isinstance(name, str) or len(name) > 200 or None in (start, end, status):
                raise ValueError
            discounts = row.get('discounts')
            discount = (_number(discounts[0].get('discount')) if isinstance(discounts, list)
                        and len(discounts) == 1 and isinstance(discounts[0], dict)
                        and _number(row.get('discount_type')) == 1 else None)
            if discount is not None and not 1 <= discount <= 99:
                discount = None
            items.append({'activity_id': identifier, 'name': name, 'discount_tenths': discount,
                          'product_count': None, 'activity_status': status, 'start_time': start, 'end_time': end})
    except (ValueError, TypeError):
        _fail('PLATFORM_READ_FAILED')
    return {'items': items, 'page': params.page, 'page_size': params.page_size, 'total': total}


async def _add(host, session, params):
    original = await _activity(host, session, params.activity_id)
    _rule(original, params.discount_tenths)
    existing = _rows(original)
    already = [value for value in params.product_ids if value in existing]
    missing = [value for value in params.product_ids if value not in existing]
    before_count = len(existing)
    if not missing:
        return {'activity_id': params.activity_id, 'requested_product_ids': params.product_ids,
                'added_product_ids': [], 'already_product_ids': already, 'before_count': before_count,
                'after_count': before_count, 'preserved_originals': True}
    start, end = _number(original.get('start_time')), _number(original.get('end_time'))
    if start is None or end is None or start > end:
        _fail('PLATFORM_READ_FAILED')
    additions = []
    for identifier in missing:
        found = await _request(host, session, 'product', {'product_id': identifier, 'start_time': start, 'end_time': end})
        rows = found.get('data') if isinstance(found, dict) else None
        if not isinstance(rows, list):
            _fail('PLATFORM_READ_FAILED')
        try:
            matches = [row for row in rows if isinstance(row, dict) and _id(row.get('product_id')) == identifier]
        except ValueError:
            _fail('PLATFORM_READ_FAILED')
        if len(matches) != 1:
            _fail('PRODUCT_INELIGIBLE', '商品不在可添加范围')
        row = matches[0]
        if row.get('allow') not in (True, 1, '1') or row.get('in_campaign') in (True, 1, '1'):
            _fail('PRODUCT_INELIGIBLE', '商品不能加入此活动')
        additions.append({key: row[key] for key in _PROJECTED if key in row})
    candidate = {**original, 'activity_products': [*original['activity_products'], *additions]}
    checked = await _request(host, session, 'check', {'full_discount_activity': candidate})
    if not isinstance(checked, dict) or any(value is not None for value in checked.values()):
        _fail('PREFLIGHT_REJECTED', '平台提示活动需要人工核对')
    current = await _activity(host, session, params.activity_id)
    if current != original:
        _fail('ACTIVITY_CHANGED', '活动已变化，请重新读取')
    # The platform provides a whole-activity update, not an atomic append. Never
    # retry after dispatch: a timeout can mean the write already succeeded.
    await _update_once(host, session, 'update', {'full_discount_activity': candidate})

    async def verify():
        final = await _activity(host, session, params.activity_id)
        final_rows = _rows(final)
        if (not _same_rules(original, final) or len(final_rows) != before_count + len(missing)
                or not set(existing).issubset(final_rows) or not set(missing).issubset(final_rows)
                or any(existing[key].get('activity_skus') != final_rows[key].get('activity_skus') for key in existing)):
            _fail('MARKETING_RESULT_UNKNOWN', '活动更新后需要人工核对')
        return len(final_rows)

    after_count = await _confirm(verify, params.activity_id, preservation=(params, original))
    return {'activity_id': params.activity_id, 'requested_product_ids': params.product_ids,
            'added_product_ids': missing, 'already_product_ids': already, 'before_count': before_count,
            'after_count': after_count, 'preserved_originals': True}


async def _gift_record(host, session, activity_id):
    data = await _request(host, session, 'gift_record', {'activity_id': activity_id})
    records = data.get('records') if isinstance(data, dict) else None
    if not isinstance(records, list):
        _fail('PLATFORM_READ_FAILED')
    try:
        matched = [row for row in records if isinstance(row, dict) and _id(row.get('apply_id')) == activity_id]
    except (ValueError, TypeError):
        _fail('PLATFORM_READ_FAILED')
    if len(matched) != 1:
        _fail('ACTIVITY_MISMATCH')
    return matched[0]


async def _gift_detail(host, session, activity_id):
    record = await _gift_record(host, session, activity_id)
    detail = await _request(host, session, 'gift_detail', {'activity_id': activity_id})
    if not isinstance(detail, dict) or not isinstance(detail.get('basic_rule'), dict):
        _fail('PLATFORM_READ_FAILED')
    rule, products = detail['basic_rule'], detail.get('apply_products')
    count = _number(record.get('product_num'))
    if (not isinstance(products, list) or count is None or len(products) != count
            or _number(detail.get('participate_type')) != 1):
        _fail('ACTIVITY_MISMATCH', '活动商品清单不完整或不是指定商品活动')
    try:
        _id(rule.get('activity_id'))
        ids = [_id(row.get('product_id')) for row in products if isinstance(row, dict)]
        if len(ids) != len(products) or len(set(ids)) != len(ids):
            raise ValueError('invalid products')
        if any(not isinstance(row.get('allowance_info'), dict)
               or _number(row['allowance_info'].get('coupon_value')) is None for row in products):
            raise ValueError('invalid gift amounts')
    except (ValueError, TypeError):
        _fail('PLATFORM_READ_FAILED')
    return record, detail


async def _gift_list(host, session, params):
    if params.activity_id:
        record, detail = await _gift_detail(host, session, params.activity_id)
        items = []
        products = detail['apply_products']
        start = (params.page - 1) * params.page_size
        for row in products[start:start + params.page_size]:
            amount = _number(row['allowance_info']['coupon_value'])
            items.append({'product_id': _id(row['product_id']), 'amount_fen': amount,
                          'amount_yuan': amount // 100 if amount % 100 == 0 else None})
        return {'activity_id': params.activity_id, 'name': record.get('apply_name', ''), 'items': items,
                'page': params.page, 'page_size': params.page_size, 'total': len(products)}
    data = await _request(host, session, 'gift_list', {'page': params.page, 'page_size': params.page_size})
    rows, total = (data.get('records'), _number(data.get('total'))) if isinstance(data, dict) else (None, None)
    if not isinstance(rows, list) or len(rows) > params.page_size or total is None or total < len(rows):
        _fail('PLATFORM_READ_FAILED')
    try:
        items = []
        for row in rows:
            name = row.get('apply_name')
            start, end, status, count = (_number(row.get('activity_start_time')),
                                         _number(row.get('activity_end_time')),
                                         _number(row.get('status')), _number(row.get('product_num')))
            if not isinstance(name, str) or len(name) > 200 or None in (start, end, status, count):
                raise ValueError('invalid record')
            items.append({'activity_id': _id(row.get('apply_id')), 'name': name, 'activity_status': status,
                          'start_time': start, 'end_time': end, 'product_count': count})
    except (ValueError, TypeError, AttributeError):
        _fail('PLATFORM_READ_FAILED')
    return {'items': items, 'page': params.page, 'page_size': params.page_size, 'total': total}


def _gift_exclusions(detail):
    rows = detail.get('full_shop_black_products')
    if rows is None:
        return []
    if not isinstance(rows, list):
        _fail('PLATFORM_READ_FAILED', '活动排除商品信息不完整')
    try:
        identifiers = [_id(row.get('product_id') if isinstance(row, dict) else row) for row in rows]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError('duplicate excluded product')
    except (ValueError, TypeError):
        _fail('PLATFORM_READ_FAILED', '活动排除商品信息不完整')
    return sorted(identifiers)


async def _gift_add(host, session, params):
    _, original = await _gift_detail(host, session, params.activity_id)
    rule, products = original['basic_rule'], original['apply_products']
    exclusions = _gift_exclusions(original)
    start, end = _number(rule.get('activity_start_time')), _number(rule.get('activity_end_time'))
    if (start is None or end is None or start > end or not isinstance(rule.get('activity_name'), str)
            or _number(rule.get('deduction_discount_type')) is None):
        _fail('PLATFORM_READ_FAILED')
    existing = {_id(row['product_id']): row for row in products}
    desired = {item.product_id: item.amount_yuan * 100 for item in params.gift_products}
    added = [key for key in desired if key not in existing]
    changed = [key for key in desired if key in existing
               and _number(existing[key]['allowance_info']['coupon_value']) != desired[key]]
    already = [key for key in desired if key in existing and key not in changed]
    if not added and not changed:
        return {'activity_id': params.activity_id, 'requested_product_ids': list(desired),
                'product_amounts': [item.model_dump() for item in params.gift_products],
                'added_product_ids': [], 'updated_product_ids': [], 'already_product_ids': already,
                'before_count': len(existing), 'after_count': len(existing), 'preserved_originals': True}

    deductions = []
    for identifier, row in existing.items():
        allowance = row['allowance_info']
        item = {'product_id': identifier, 'shop_deduction_credit': desired.get(identifier, _number(allowance['coupon_value']))}
        if allowance.get('max_shop_deduction_credit') is not None:
            item['max_shop_deduction_credit'] = allowance['max_shop_deduction_credit']
        if isinstance(row.get('product_name'), str):
            item['name'] = row['product_name']
        if isinstance(row.get('img_url'), str):
            item['img'] = row['img_url']
        deductions.append(item)
    for identifier in added:
        found = await _request(host, session, 'gift_product', {'product_id': identifier,
            'activity_id': _id(rule['activity_id']), 'apply_id': params.activity_id, 'start_time': start, 'end_time': end})
        rows = found.get('products') if isinstance(found, dict) else None
        if not isinstance(rows, list):
            _fail('PLATFORM_READ_FAILED')
        try:
            matches = [row for row in rows if isinstance(row, dict) and _id(row.get('product_id')) == identifier]
        except (ValueError, TypeError):
            _fail('PLATFORM_READ_FAILED')
        if len(matches) != 1 or matches[0].get('status') is not True or matches[0].get('reject_reason'):
            _fail('PRODUCT_INELIGIBLE', '商品不能加入该新人礼金活动')
        item = {'product_id': identifier, 'shop_deduction_credit': desired[identifier]}
        if isinstance(matches[0].get('product_name'), str):
            item['name'] = matches[0]['product_name']
        if isinstance(matches[0].get('img_url'), str):
            item['img'] = matches[0]['img_url']
        deductions.append(item)

    common = {'product_deductions': deductions, 'apply_name': rule['activity_name'],
              'activity_start_time': start, 'activity_end_time': end,
              'deduction_discount_type': _number(rule['deduction_discount_type']),
              'participate_type': original['participate_type']}
    if original.get('shop_deduction') is not None:
        common['shop_deduction'] = original['shop_deduction']
    checked = await _request(host, session, 'gift_check', {**common, 'activity_id': ''})
    if not isinstance(checked, dict) or any(value is not None for value in checked.values()):
        _fail('PREFLIGHT_REJECTED', '平台提示新人礼金需要人工核对')
    _, current = await _gift_detail(host, session, params.activity_id)
    if current != original:
        _fail('ACTIVITY_CHANGED', '活动已变化，请重新读取')
    await _update_once(host, session, 'gift_update', {
        **common, 'apply_id': params.activity_id, 'full_shop_black_products': exclusions})

    async def verify():
        _, final = await _gift_detail(host, session, params.activity_id)
        final_rows = {_id(row['product_id']): row for row in final['apply_products']}
        if (final['basic_rule'] != rule or final['participate_type'] != original['participate_type']
                or final.get('shop_deduction') != original.get('shop_deduction')
                or _gift_exclusions(final) != exclusions
                or len(final_rows) != len(existing) + len(added) or not set(existing).issubset(final_rows)
                or any(identifier not in final_rows or _number(final_rows[identifier]['allowance_info']['coupon_value']) != amount
                       for identifier, amount in desired.items())
                or any(final_rows[key]['allowance_info'] != row['allowance_info']
                       for key, row in existing.items() if key not in desired)):
            _fail('MARKETING_RESULT_UNKNOWN', '新人礼金更新后需要人工核对')
        return len(final_rows)

    after_count = await _confirm(verify, params.activity_id, preservation=(params, original))
    return {'activity_id': params.activity_id, 'requested_product_ids': list(desired),
            'product_amounts': [item.model_dump() for item in params.gift_products],
            'added_product_ids': added, 'updated_product_ids': changed, 'already_product_ids': already,
            'before_count': len(existing), 'after_count': after_count, 'preserved_originals': True}


async def _gift_template_id(host, session):
    data = await _request(host, session, 'gift_template', {})
    infos = data.get('activity_infos') if isinstance(data, dict) else None
    if not isinstance(infos, list):
        _fail('PLATFORM_READ_FAILED')
    # The template activity (type 4, 店铺全资礼金) is what create/check carry
    # as activity_id; never guess it when the platform does not return one.
    templates = [row for row in infos if isinstance(row, dict) and _number(row.get('type')) == 4]
    if len(templates) != 1:
        _fail('GIFT_TEMPLATE_UNAVAILABLE', f'新人礼金模板活动不可用（返回 {len(infos)} 条）')
    try:
        return _id(templates[0].get('activity_id'))
    except ValueError:
        _fail('GIFT_TEMPLATE_UNAVAILABLE', '新人礼金模板活动编号无效')


async def _gift_available(host, session, product_ids, begin, end):
    data = await _request(host, session, 'gift_available',
                          {'product_ids': product_ids, 'start_time': begin, 'end_time': end})
    if not isinstance(data, list):
        _fail('PLATFORM_READ_FAILED')
    found = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        try:
            product_id = _id(row.get('product_id'))
        except ValueError:
            continue
        if product_id in product_ids and product_id not in found:
            found[product_id] = row
    for product_id in product_ids:
        row = found.get(product_id)
        if row is None:
            _fail('PRODUCT_INELIGIBLE', '商品不在可添加范围')
        reject_msg = row.get('reject_msg') if isinstance(row.get('reject_msg'), str) else ''
        if row.get('allow') not in (True, 1, '1') or reject_msg \
                or _number(row.get('reject_type')) not in (None, 0) \
                or row.get('is_not_for_sale') in (True, 1, '1'):
            _fail('PRODUCT_INELIGIBLE', '商品不能加入新人礼金活动' + (f'：{reject_msg[:60]}' if reject_msg else ''))
        if not isinstance(row.get('name'), str) or not row['name'] \
                or not isinstance(row.get('img'), str) or not row['img']:
            _fail('PLATFORM_READ_FAILED', '平台未返回商品名称或图片')
    return found


async def _gift_validate(host, session, params, begin, end):
    """Run the captured pre-submit validations in page order: 2, 3, then 1."""
    products = [{'product_id': item.product_id, 'credit_fen': item.amount_yuan * 100}
                for item in params.gift_products]
    for validate_type in (2, 3, 1):
        data = await _request(host, session, 'gift_validate',
                              {'validate_type': validate_type, 'start_time': begin,
                               'end_time': end, 'gift_products': products})
        if not isinstance(data, dict):
            _fail('PLATFORM_READ_FAILED')
        info = data.get('activity_check_info')
        if info is not None and not (isinstance(info, dict) and info.get('check_pass') is True):
            reason = info.get('reject_reason') if isinstance(info, dict) else None
            _fail('PREFLIGHT_REJECTED',
                  f'平台校验未通过（validate_type={validate_type}）：{str(reason or info)[:160]}')
        checks = data.get('product_check_infos')
        if checks:
            if not isinstance(checks, dict):
                _fail('PLATFORM_READ_FAILED')
            for product_id, check in checks.items():
                if isinstance(check, dict) and check.get('check_pass') is True:
                    continue
                reason = check.get('reject_reason') if isinstance(check, dict) else None
                code = check.get('reject_reason_code') if isinstance(check, dict) else None
                _fail('PREFLIGHT_REJECTED',
                      f'平台校验未通过（validate_type={validate_type}，商品 {product_id}'
                      + (f'，{code}' if code else '') + f'）：{str(reason or check)[:160]}')


async def _gift_create(host, session, params):
    begin = int(time.time())
    end = begin + params.duration_days * 86400
    template_id = await _gift_template_id(host, session)
    wanted = [item.product_id for item in params.gift_products]
    available = await _gift_available(host, session, wanted, begin, end)
    deductions = [{'name': available[item.product_id]['name'], 'img': available[item.product_id]['img'],
                   'product_id': item.product_id, 'shop_deduction_credit': item.amount_yuan * 100}
                  for item in params.gift_products]
    common = {'activity_id': template_id, 'product_deductions': deductions,
              'apply_name': params.title, 'activity_start_time': begin, 'activity_end_time': end,
              'deduction_discount_type': 0, 'create_source': 'marketing_tool_page_create',
              'participate_type': 1}
    await _gift_validate(host, session, params, begin, end)
    checked = await _request(host, session, 'gift_check', common)
    if not isinstance(checked, dict):
        _fail('PLATFORM_READ_FAILED')
    blocked = {key: checked.get(key) for key in _SD_CHECK_KEYS if checked.get(key) is not None}
    if blocked:
        _fail('PREFLIGHT_REJECTED', f'平台提示新人礼金需要人工核对：{str(blocked)[:160]}')
    # Submit exactly once: a transport failure may follow a platform commit,
    # so _request maps it to MARKETING_RESULT_UNKNOWN and nothing retries.
    created = await _request(host, session, 'gift_create',
                             {**common, 'full_shop_black_products': [],
                              'renew_switch_on': params.renew_switch_on})
    try:
        apply_id = _id(created.get('apply_id') if isinstance(created, dict) else None)
    except ValueError:
        _fail('MARKETING_RESULT_UNKNOWN', '新人礼金创建后需要人工核对')

    async def verify():
        record, detail = await _gift_detail(host, session, apply_id)
        rule = detail['basic_rule']
        final = {_id(row['product_id']): _number(row['allowance_info']['coupon_value'])
                 for row in detail['apply_products']}
        desired = {item.product_id: item.amount_yuan * 100 for item in params.gift_products}
        if (_number(record.get('status')) != 3 or record.get('apply_name') != params.title
                or _number(record.get('product_num')) != len(wanted)
                or _number(rule.get('activity_start_time')) != begin
                or _number(rule.get('activity_end_time')) != end
                or _number(rule.get('deduction_discount_type')) != 0
                or rule.get('renew_switch_on') is not params.renew_switch_on
                or final != desired):
            _fail('MARKETING_RESULT_UNKNOWN', '新人礼金创建后需要人工核对')
        return len(final)

    after_count = await _confirm(verify, apply_id)
    return {'activity_id': apply_id, 'name': params.title, 'requested_product_ids': wanted,
            'product_amounts': [item.model_dump() for item in params.gift_products],
            'after_count': after_count, 'start_time': begin, 'end_time': end,
            'renew_switch_on': params.renew_switch_on}


def _sd_time(epoch):
    return datetime.fromtimestamp(epoch, _SD_TZ).strftime('%Y-%m-%d %H:%M:%S')


def _sd_epoch(text):
    try:
        return int(datetime.strptime(text, '%Y-%m-%d %H:%M:%S').replace(tzinfo=_SD_TZ).timestamp())
    except (ValueError, TypeError):
        return None


def _sd_sku_rule(sku):
    rule = sku.get('activity_rule') if isinstance(sku, dict) else None
    rules = rule.get('discount_rule_list') if isinstance(rule, dict) else None
    if not isinstance(rules, list) or len(rules) != 1 or not isinstance(rules[0], dict):
        raise ValueError('invalid sku rule')
    info = rules[0].get('discount_info')
    discount = info.get('activity_price_discount') if isinstance(info, dict) else None
    if not isinstance(discount, dict):
        raise ValueError('invalid sku discount')
    limit = rule.get('campaign_resource')
    trade = limit.get('user_limit') if isinstance(limit, dict) else None
    trade = trade.get('trade_limit') if isinstance(trade, dict) else None
    user_limit = _number(trade.get('user_limit')) if isinstance(trade, dict) else None
    return _number(discount.get('discount_type')), _number(discount.get('discount_value')), user_limit


async def _sd_detail(host, session, activity_id):
    data = await _request(host, session, 'sd_detail', {'activity_id': activity_id})
    detail = data.get('time_buy_activity_detail') if isinstance(data, dict) else None
    if not isinstance(detail, dict):
        _fail('PLATFORM_READ_FAILED')
    info, moment = detail.get('activity_info'), detail.get('activity_time')
    common, extra = detail.get('activity_common_config'), detail.get('time_buy_extra_config')
    rows = detail.get('activity_product_list')
    if not all(isinstance(value, dict) for value in (info, moment, common, extra)) or not isinstance(rows, list):
        _fail('PLATFORM_READ_FAILED')
    try:
        if _id(info.get('activity_id')) != activity_id:
            _fail('ACTIVITY_MISMATCH')
        if info.get('activity_code') != 'OrdinaryTimeBuy':
            _fail('ACTIVITY_MISMATCH', '活动不是普通降价促销')
        if _number(info.get('status')) != 2:
            _fail('ACTIVITY_NOT_FOUND', '活动不在进行中')
        name = info.get('activity_name')
        begin, end, warm = (_number(moment.get('start_time')), _number(moment.get('end_time')),
                            _number(moment.get('warm_up_time')))
        campaign_id = _id(common.get('campaign_id'))
        if not isinstance(name, str) or len(name) > 200 or None in (begin, end, warm) or begin > end:
            raise ValueError('invalid activity header')
        products, modes = {}, set()
        for row in rows:
            product = row.get('product_info') if isinstance(row, dict) else None
            sku_rows = row.get('activity_sku_list') if isinstance(row, dict) else None
            if not isinstance(product, dict) or not isinstance(sku_rows, list) or not sku_rows:
                raise ValueError('invalid activity product')
            product_id = _id(product.get('product_id'))
            if product_id in products or not isinstance(product.get('name'), str) \
                    or not isinstance(product.get('cover'), str):
                raise ValueError('invalid activity product')
            skus = {}
            for sku in sku_rows:
                sku_info = sku.get('sku_info') if isinstance(sku, dict) else None
                if not isinstance(sku_info, dict):
                    raise ValueError('invalid activity sku')
                sku_id = _id(sku_info.get('sku_id'))
                origin, fixed = _number(sku_info.get('origin_price')), _number(sku_info.get('activity_fixed_price'))
                discount_type, cut, user_limit = _sd_sku_rule(sku)
                if sku_id in skus or None in (origin, fixed, discount_type, cut, user_limit) \
                        or origin < 1 or fixed < 1 or user_limit < 0 \
                        or (discount_type == 3 and cut < 1):
                    raise ValueError('invalid activity sku')
                modes.add(discount_type)
                # A listing-price change during the activity can leave fixed >= origin
                # or origin - fixed != cut. Record the drift instead of failing the
                # whole read; untouched SKUs keep their original cut (see _sd_goods).
                drift = fixed >= origin or (discount_type == 3 and origin - fixed != cut)
                skus[sku_id] = {'origin': origin, 'fixed': fixed, 'cut': cut,
                                'user_limit': user_limit, 'drift': drift}
            products[product_id] = {'cover': product['cover'], 'title': product['name'],
                                    'channel_id': str(product.get('channel_id', '0')),
                                    'channel_type': _number(product.get('channel_type')) or 0, 'skus': skus}
        if len(modes) > 1 or modes - {2, 3}:
            _fail('ACTIVITY_MISMATCH', '活动优惠模式无法识别')
    except SkillExecutionError:
        raise
    except (ValueError, TypeError, AttributeError):
        _fail('PLATFORM_READ_FAILED')
    settings = {}
    for key, fallback in (('order_expire_time', '1800'), ('time_set_type', '0'), ('sold_out_type', '0')):
        value = _number(extra.get(key))
        settings[key] = str(value) if value is not None and value >= 0 else fallback
    return {'activity_id': activity_id, 'campaign_id': campaign_id, 'name': name, 'begin': begin, 'end': end,
            'warm': warm, 'renew': extra.get('renew_switch_on') is True, **settings,
            'mode': 'amount_off' if modes == {3} else 'fixed_price', 'products': products}


def _sd_goods(products, mode):
    goods = []
    for product_id, product in products.items():
        skus = []
        for sku_id, sku in product['skus'].items():
            item = {'id': sku_id, 'camp_stock_num': '0', 'user_limit': str(sku['user_limit'])}
            if mode == 'amount_off':
                # Keep the activity's original cut. Recomputing origin - fixed would
                # silently change untouched SKUs after a listing-price change.
                item['shop_svalue'] = str(sku['cut'])
            else:
                item['price'] = str(sku['fixed'])
            skus.append(item)
        goods.append({'cover': product['cover'], 'product_id': product_id, 'title': product['title'],
                      'channel_id': product['channel_id'], 'channel_type': product['channel_type'],
                      'promotion_skus': skus})
    return goods


def _sd_payload(detail, products):
    return {'activity_type': '26', 'business_code': 'OrdinaryTimeBuy',
            'shop_stype': '2' if detail['mode'] == 'amount_off' else '1',
            'title': detail['name'], 'begin_time': _sd_time(detail['begin']),
            'end_time': _sd_time(detail['end']), 'pre_begin_time': _sd_time(detail['warm']),
            'order_expire_time': detail.get('order_expire_time', '1800'),
            'promotion_goods': _sd_goods(products, detail['mode']),
            'time_set_type': detail.get('time_set_type', '0'),
            'sold_out_type': detail.get('sold_out_type', '0'),
            'limit_stock_type': '1', 'config_scope': 0,
            'limit_num_type': 0, 'user_limit_type': 1, 'renew_switch_on': detail['renew']}


async def _sd_check(host, session, payload, *, activity_id=None, campaign_id=None):
    body = {key: value for key, value in payload.items()
            if key not in ('activity_type', 'from_page', 'sync_create_activity_infos', 'renew_switch_on')}
    body['stype'] = '7'
    if activity_id is not None:
        body.update(activity_id=activity_id, campaign_id=campaign_id)
    checked = await _request(host, session, 'sd_check', body)
    if not isinstance(checked, dict) or any(
            checked.get(key) not in (None, {}, []) for key in _SD_CHECK_KEYS):
        _fail('PREFLIGHT_REJECTED', '平台提示活动需要人工核对')


async def _sd_validate(host, session, products, mode, begin, end, campaign_id=None):
    """Run the platform's two pre-submit validations (product level, then SKU level)."""
    entries = []
    for product_id, product in products.items():
        skus = [{'sku_id': sku_id,
                 'discount_type': 3 if mode == 'amount_off' else 2,
                 'discount_value': sku['cut'] if mode == 'amount_off' else sku['fixed']}
                for sku_id, sku in product['skus'].items()]
        entries.append({'product_id': product_id, 'channel_id': product['channel_id'],
                        'channel_type': product['channel_type'], 'skus': skus})
    for validate_type in (1, 3):
        data = await _request(host, session, 'sd_validate',
                              {'validate_type': validate_type, 'start_time': begin, 'end_time': end,
                               'campaign_id': campaign_id, 'products': entries})
        if not isinstance(data, dict) or 'activity_check_info' not in data:
            _fail('PLATFORM_READ_FAILED')
        info = data['activity_check_info']
        if info is not None:
            reason = str(info)[:160]
            _fail('PREFLIGHT_REJECTED', f'平台校验未通过（validate_type={validate_type}）：{reason}')


async def _sd_price_check(host, session, begin, end, title, touched):
    """Preview buyer prices for touched SKUs; returns {(product_id, sku_id): (general, lowest)}."""
    finals = {}
    for product_id, channel_id, channel_type, sku_id, price in touched:
        data = await _request(host, session, 'sd_price_check',
                              {'start_time': begin, 'end_time': end, 'title': title,
                               'product_id': product_id, 'channel_id': channel_id,
                               'channel_type': channel_type, 'sku_id': sku_id,
                               'activity_price_fen': price})
        result = data.get('promotion_subject_check_res') if isinstance(data, dict) else None
        items = result.get('promotion_subject_item_check_res_list') if isinstance(result, dict) else None
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            _fail('PLATFORM_READ_FAILED')
        item = items[0]
        code = item.get('promotion_check_res_code')
        desc = item.get('promotion_check_res_desc')
        if isinstance(code, str) and code:
            _fail('PREFLIGHT_REJECTED',
                  f'平台价格预演未通过：{str(desc or code)[:120]}')
        mapping = item.get('option_to_data_mapping')
        prices = []
        for key in ('general_final_price_info', 'lowest_final_price_info'):
            inner = mapping.get(key) if isinstance(mapping, dict) else None
            info = inner.get(key) if isinstance(inner, dict) else None
            final = info.get('sku_final_price_info') if isinstance(info, dict) else None
            value = _number(final.get('sku_final_price')) if isinstance(final, dict) else None
            if value is None or value < 0:
                _fail('PLATFORM_READ_FAILED')
            prices.append(value)
        finals[(product_id, sku_id)] = (prices[0], prices[1])
    return finals


def _sd_flag(value):
    return value in (True, 1, '1')


async def _sd_available(host, session, wanted, begin, end, campaign_id=None):
    found, page = {}, 1
    while len(found) < len(wanted) and page <= 100:
        query = {'start_time': begin, 'end_time': end, 'page': page}
        if campaign_id is not None:
            query['campaign_id'] = campaign_id
        data = await _request(host, session, 'sd_product', query)
        rows = data if isinstance(data, list) else None
        if rows is None:
            _fail('PLATFORM_READ_FAILED')
        if not rows:
            break
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                product_id = _id(row.get('product_id'))
            except ValueError:
                continue
            if product_id not in wanted or product_id in found:
                continue
            found[product_id] = {'name': row.get('name') or row.get('title'),
                                 'img': row.get('img') or row.get('cover'), 'skus': {},
                                 'allow': row.get('allow'),
                                 'in_campaign': _sd_flag(row.get('in_campaign')),
                                 'in_activity': bool(row.get('product_activity')),
                                 'reject_type': _number(row.get('reject_type')),
                                 'reject_msg': row.get('reject_msg') if isinstance(row.get('reject_msg'), str) else '',
                                 'not_for_sale': _sd_flag(row.get('is_not_for_sale'))}
        page += 1
    if len(found) < len(wanted):
        _fail('PRODUCT_INELIGIBLE', '商品不在可添加范围')
    await _sd_fill_sku_details(host, session, found, begin, end)
    return found


async def _sd_sku_origins(host, session, product_ids, begin, end):
    """SKU origin prices for products already in the activity (not in selection lists)."""
    holder = {product_id: {'name': None, 'img': None, 'skus': {}} for product_id in product_ids}
    await _sd_fill_sku_details(host, session, holder, begin, end)
    return holder


async def _sd_fill_sku_details(host, session, found, begin, end):
    data = await _request(host, session, 'sd_sku_list',
                          {'product_ids': list(found), 'start_time': begin, 'end_time': end})
    rows = data if isinstance(data, list) else None
    if rows is None:
        _fail('PLATFORM_READ_FAILED')
    details = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            product_id = _id(row.get('product_id'))
        except ValueError:
            continue
        if product_id in found and product_id not in details:
            details[product_id] = row
    for product_id, item in found.items():
        detail = details.get(product_id)
        sku_rows = detail.get('sku_list') if isinstance(detail, dict) else None
        if not isinstance(sku_rows, list) or not sku_rows:
            _fail('PRODUCT_INELIGIBLE', 'SKU明细不可用')
        skus = {}
        for sku in sku_rows:
            if not isinstance(sku, dict):
                continue
            try:
                sku_id = _id(sku.get('sku_id', sku.get('id')))
            except ValueError:
                continue
            origin = _number(sku.get('origin_price'))
            if origin is None or origin < 1 or sku_id in skus:
                continue
            skus[sku_id] = origin
        if not skus:
            _fail('PRODUCT_INELIGIBLE', 'SKU明细不可用')
        item['skus'] = skus
        channel_id = detail.get('channel_id')
        channel_type = _number(detail.get('channel_type'))
        item['channel_id'] = str(channel_id) if isinstance(channel_id, str) and channel_id.isdigit() else '0'
        item['channel_type'] = channel_type if channel_type is not None and channel_type >= 0 else 0
        if not isinstance(item['name'], str):
            item['name'] = detail.get('title') or detail.get('name')
        if not isinstance(item['img'], str):
            item['img'] = detail.get('img') or detail.get('cover')


def _sd_eligible(row):
    """Platform eligibility from the captured selection response; returns a reason or ''."""
    if row['not_for_sale']:
        return '商品不在售'
    if row['reject_type'] not in (None, 0) or row['reject_msg']:
        return '平台拒绝该商品参加活动' + (f"：{row['reject_msg'][:60]}" if row['reject_msg'] else '')
    if row['in_campaign'] or row['in_activity']:
        return '商品已在其他活动中'
    if not _sd_flag(row['allow']):
        return '商品不能加入此活动'
    return ''


def _sd_verify_available(available, discount_products):
    for item in discount_products:
        row = available[item.product_id]
        reason = _sd_eligible(row)
        if reason:
            _fail('PRODUCT_INELIGIBLE', reason)
        if not isinstance(row['name'], str) or not isinstance(row['img'], str):
            _fail('PLATFORM_READ_FAILED')
        if not row['skus']:
            _fail('PRODUCT_INELIGIBLE', 'SKU明细不可用')
        for sku in item.skus:
            if sku.sku_id not in row['skus']:
                _fail('PRODUCT_INELIGIBLE', 'SKU不在可添加范围')
            if row['skus'][sku.sku_id] != sku.listing_price_fen:
                _fail('PRICE_GUARDRAIL', '上货价与平台不一致')


def _sd_verify_new_skus(available, discount_products, existing):
    """Price-check SKUs newly added to products already in the activity."""
    for item in discount_products:
        current = existing[item.product_id]['skus']
        fresh = [sku for sku in item.skus if sku.sku_id not in current]
        if not fresh:
            continue
        row = available[item.product_id]
        for sku in fresh:
            if sku.sku_id not in row['skus']:
                _fail('PRODUCT_INELIGIBLE', 'SKU不在可添加范围')
            if row['skus'][sku.sku_id] != sku.listing_price_fen:
                _fail('PRICE_GUARDRAIL', '上货价与平台不一致')


def _sd_prices(discount_products, finals=None):
    prices = []
    for item in discount_products:
        for sku in item.skus:
            entry = {'product_id': item.product_id, 'sku_id': sku.sku_id,
                     'activity_price_fen': sku.activity_price_fen}
            preview = (finals or {}).get((item.product_id, sku.sku_id))
            if preview is not None:
                entry['general_final_price_fen'], entry['lowest_final_price_fen'] = preview
            prices.append(entry)
    return prices


def _sd_verify_final(detail, discount_products):
    for item in discount_products:
        product = detail['products'].get(item.product_id)
        if product is None:
            return False
        for sku in item.skus:
            current = product['skus'].get(sku.sku_id)
            if current is None or current['fixed'] != sku.activity_price_fen \
                    or current['origin'] != sku.listing_price_fen:
                return False
    return True


def _sd_preserved(before, after, touched, mode):
    # Compare the value the activity actually pins: the cut in amount-off mode,
    # the fixed price otherwise. Origin/fixed may legitimately move after a
    # listing-price change without the discount itself changing.
    pinned = 'cut' if mode == 'amount_off' else 'fixed'
    for product_id, product in before.items():
        current = after.get(product_id)
        if current is None:
            return False
        for sku_id, sku in product['skus'].items():
            if (product_id, sku_id) in touched:
                continue
            now = current['skus'].get(sku_id)
            if now is None or now[pinned] != sku[pinned] or now['user_limit'] != sku['user_limit']:
                return False
    return True


async def _sd_list(host, session, params):
    if params.activity_id:
        detail = await _sd_detail(host, session, params.activity_id)
        rows = list(detail['products'].items())
        start = (params.page - 1) * params.page_size
        items = [{'product_id': product_id,
                  'skus': [{'product_id': product_id, 'sku_id': sku_id,
                            'origin_price_fen': sku['origin'], 'activity_price_fen': sku['fixed'],
                            'user_limit': sku['user_limit']} for sku_id, sku in product['skus'].items()]}
                 for product_id, product in rows[start:start + params.page_size]]
        return {'activity_id': params.activity_id, 'name': detail['name'], 'mode': detail['mode'],
                'items': items, 'page': params.page, 'page_size': params.page_size, 'total': len(rows)}
    found, page = [], 1
    while page <= 50:
        data = await _request(host, session, 'sd_list', {'page': page, 'page_size': 20})
        rows = data.get('flash_list') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            _fail('PLATFORM_READ_FAILED')
        if not rows:
            break
        try:
            for row in rows:
                if not isinstance(row, dict) or row.get('business_code') != 'OrdinaryTimeBuy':
                    continue
                name, status = row.get('title'), _number(row.get('status'))
                begin, end = _sd_epoch(row.get('begin_time')), _sd_epoch(row.get('end_time'))
                count, stype = _number(row.get('product_total')), _number(row.get('shop_stype'))
                renew = row.get('renew_result')
                if not isinstance(name, str) or len(name) > 200 or None in (status, begin, end, count, stype):
                    raise ValueError('invalid activity row')
                found.append({'activity_id': _id(row.get('merchant_activity_id')), 'name': name,
                              'mode': 'amount_off' if stype == 2 else 'fixed_price',
                              'activity_status': status, 'start_time': begin, 'end_time': end,
                              'product_count': count,
                              'renew': isinstance(renew, dict) and renew.get('renew_switch_on') is True})
        except (ValueError, TypeError, AttributeError):
            _fail('PLATFORM_READ_FAILED')
        if len(rows) < 20:
            break
        page += 1
    if params.operation == 'verify':
        if page > 50:
            _fail('MARKETING_RESULT_UNKNOWN', '活动列表不完整')
        return {'items': found, 'total': len(found)}
    start = (params.page - 1) * params.page_size
    return {'items': found[start:start + params.page_size], 'page': params.page,
            'page_size': params.page_size, 'total': len(found)}


async def _sd_create(host, session, params):
    begin = int(time.time())
    end = begin + params.duration_days * 86400
    wanted = [item.product_id for item in params.discount_products]
    available = await _sd_available(host, session, set(wanted), begin, end)
    _sd_verify_available(available, params.discount_products)
    products = {}
    for item in params.discount_products:
        row = available[item.product_id]
        products[item.product_id] = {'cover': row['img'], 'title': row['name'],
            'channel_id': row['channel_id'], 'channel_type': row['channel_type'],
            'skus': {sku.sku_id: {'origin': sku.listing_price_fen, 'fixed': sku.activity_price_fen,
                                  'cut': sku.listing_price_fen - sku.activity_price_fen, 'user_limit': 1}
                     for sku in item.skus}}
    if any(sku.listing_price_fen - sku.activity_price_fen != 100
           for item in params.discount_products for sku in item.skus):
        _fail('PRICE_GUARDRAIL', '创建活动直降额须为1元')
    detail = {'mode': 'amount_off', 'name': params.title, 'begin': begin, 'end': end, 'warm': begin,
              'renew': False}
    payload = {**_sd_payload(detail, products), 'from_page': 'marketing_tool_page_create',
               'sync_create_activity_infos': []}
    touched = [(item.product_id, products[item.product_id]['channel_id'],
                products[item.product_id]['channel_type'], sku.sku_id, sku.activity_price_fen)
               for item in params.discount_products for sku in item.skus]
    finals = await _sd_price_check(host, session, begin, end, params.title, touched)
    await _sd_validate(host, session, products, 'amount_off', begin, end)
    await _sd_check(host, session, payload)
    created = await _request(host, session, 'sd_create', payload)
    try:
        activity_id = _id(created.get('campagin_id') if isinstance(created, dict) else None)
    except ValueError:
        _fail('MARKETING_RESULT_UNKNOWN', '活动创建后需要人工核对')

    async def verify():
        final = await _sd_detail(host, session, activity_id)
        if final['mode'] != 'amount_off' or set(final['products']) != set(wanted) \
                or not _sd_verify_final(final, params.discount_products) \
                or any(final['products'][item.product_id]['skus'][sku.sku_id]['cut'] != 100
                       for item in params.discount_products for sku in item.skus):
            _fail('MARKETING_RESULT_UNKNOWN', '活动创建后需要人工核对')
        return final

    final = await _confirm(verify, activity_id)
    return {'activity_id': activity_id, 'campaign_id': final['campaign_id'],
            'requested_product_ids': wanted, 'sku_prices': _sd_prices(params.discount_products, finals),
            'after_count': len(final['products'])}


async def _sd_add(host, session, params):
    original = await _sd_detail(host, session, params.activity_id)
    existing = original['products']
    requested = [item.product_id for item in params.discount_products]
    added = [value for value in requested if value not in existing]
    updated, already = [], []
    for item in params.discount_products:
        if item.product_id in added:
            continue
        current = existing[item.product_id]['skus']
        if all(sku.sku_id in current and current[sku.sku_id]['fixed'] == sku.activity_price_fen
               and current[sku.sku_id]['origin'] == sku.listing_price_fen for sku in item.skus):
            already.append(item.product_id)
        else:
            updated.append(item.product_id)
    receipt = {'activity_id': params.activity_id, 'campaign_id': original['campaign_id'],
               'requested_product_ids': requested, 'sku_prices': _sd_prices(params.discount_products),
               'added_product_ids': added, 'updated_product_ids': updated, 'already_product_ids': already,
               'before_count': len(existing), 'after_count': len(existing) + len(added),
               'preserved_originals': True}
    if not added and not updated:
        return receipt
    with_new_skus = [item.product_id for item in params.discount_products
                     if item.product_id in updated
                     and any(sku.sku_id not in existing[item.product_id]['skus'] for sku in item.skus)]
    available = {}
    if added:
        available = await _sd_available(host, session, set(added), original['begin'], original['end'],
                                        campaign_id=original['campaign_id'])
        _sd_verify_available(available, [item for item in params.discount_products
                                         if item.product_id in added])
    if with_new_skus:
        origins = await _sd_sku_origins(host, session, with_new_skus, original['begin'], original['end'])
        _sd_verify_new_skus(origins, [item for item in params.discount_products
                                      if item.product_id in with_new_skus], existing)
    candidate = {product_id: {'cover': product['cover'], 'title': product['title'],
                              'channel_id': product['channel_id'], 'channel_type': product['channel_type'],
                              'skus': {sku_id: dict(sku) for sku_id, sku in product['skus'].items()}}
                 for product_id, product in existing.items()}
    touched = set()
    for item in params.discount_products:
        if item.product_id in added:
            row = available[item.product_id]
            candidate[item.product_id] = {'cover': row['img'], 'title': row['name'],
                'channel_id': row['channel_id'], 'channel_type': row['channel_type'], 'skus': {}}
        for sku in item.skus:
            current = candidate[item.product_id]['skus'].get(sku.sku_id)
            if current is not None and current['origin'] != sku.listing_price_fen:
                _fail('PRICE_GUARDRAIL', '上货价与平台不一致')
            candidate[item.product_id]['skus'][sku.sku_id] = {
                'origin': sku.listing_price_fen, 'fixed': sku.activity_price_fen,
                'cut': sku.listing_price_fen - sku.activity_price_fen,
                'user_limit': current['user_limit'] if current is not None else 1}
            touched.add((item.product_id, sku.sku_id))
    payload = _sd_payload(original, candidate)
    preview = [(item.product_id, candidate[item.product_id]['channel_id'],
                candidate[item.product_id]['channel_type'], sku.sku_id, sku.activity_price_fen)
               for item in params.discount_products for sku in item.skus
               if (item.product_id, sku.sku_id) in touched]
    finals = await _sd_price_check(host, session, original['begin'], original['end'],
                                   original['name'], preview)
    receipt['sku_prices'] = _sd_prices(params.discount_products, finals)
    await _sd_validate(host, session, candidate, original['mode'], original['begin'], original['end'],
                       campaign_id=original['campaign_id'])
    await _sd_check(host, session, payload, activity_id=params.activity_id,
                    campaign_id=original['campaign_id'])
    if await _sd_detail(host, session, params.activity_id) != original:
        _fail('ACTIVITY_CHANGED', '活动已变化，请重新读取')
    written = await _update_once(host, session, 'sd_update', {
        **payload, 'activity_id': params.activity_id, 'campaign_id': original['campaign_id']})

    async def verify():
        final = await _sd_detail(host, session, params.activity_id)
        if (final['campaign_id'] != original['campaign_id'] or final['mode'] != original['mode']
                or len(final['products']) != len(existing) + len(added)
                or not _sd_verify_final(final, params.discount_products)
                or not _sd_preserved(existing, final['products'], touched, original['mode'])):
            _fail('MARKETING_RESULT_UNKNOWN', '活动更新后需要人工核对')

    await _confirm(verify, params.activity_id, written, preservation=(params, original))
    return receipt


async def _sd_remove(host, session, params):
    original = await _sd_detail(host, session, params.activity_id)
    existing = original['products']
    removed = [value for value in params.product_ids if value in existing]
    absent = [value for value in params.product_ids if value not in existing]
    receipt = {'activity_id': params.activity_id, 'requested_product_ids': params.product_ids,
               'removed_product_ids': removed, 'absent_product_ids': absent,
               'before_count': len(existing), 'after_count': len(existing) - len(removed),
               'preserved_originals': True}
    if not removed:
        return receipt
    candidate = {product_id: product for product_id, product in existing.items()
                 if product_id not in removed}
    if not candidate:
        _fail('PREFLIGHT_REJECTED', '活动不能清空，至少保留一个商品')
    payload = _sd_payload(original, candidate)
    await _sd_check(host, session, payload, activity_id=params.activity_id,
                    campaign_id=original['campaign_id'])
    if await _sd_detail(host, session, params.activity_id) != original:
        _fail('ACTIVITY_CHANGED', '活动已变化，请重新读取')
    written = await _update_once(host, session, 'sd_update', {
        **payload, 'activity_id': params.activity_id, 'campaign_id': original['campaign_id']})

    async def verify():
        final = await _sd_detail(host, session, params.activity_id)
        if (final['campaign_id'] != original['campaign_id'] or final['mode'] != original['mode']
                or set(final['products']) != set(candidate)
                or not _sd_preserved(candidate, final['products'], set(), original['mode'])):
            _fail('MARKETING_RESULT_UNKNOWN', '活动更新后需要人工核对')

    await _confirm(verify, params.activity_id, written, preservation=(params, original))
    return receipt


def _preserved_digest(params, detail):
    # Keep the original preservation check across delayed readbacks, without
    # uploading or persisting the store's other products.
    if params.promotion_type == 'product_coupon':
        terms, products, _ = detail
        stable = [terms.model_dump(), sorted(products.difference(params.product_ids))]
    elif params.promotion_type == 'newcomer_gift':
        touched = {item.product_id for item in params.gift_products}
        rows = {_id(row['product_id']): row['allowance_info'] for row in detail['apply_products']
                if _id(row['product_id']) not in touched}
        stable = [detail['basic_rule'], detail.get('shop_deduction'), _gift_exclusions(detail), rows]
    elif params.promotion_type == 'single_discount':
        touched = {(item.product_id, sku.sku_id) for item in params.discount_products for sku in item.skus}
        pinned = 'cut' if detail['mode'] == 'amount_off' else 'fixed'
        rows = {pid: {sid: [sku[pinned], sku['user_limit']] for sid, sku in item['skus'].items()
                      if (pid, sid) not in touched}
                for pid, item in detail['products'].items() if pid not in params.product_ids}
        stable = [detail['campaign_id'], detail['mode'], {pid: row for pid, row in rows.items() if row}]
    else:
        rows = {pid: row.get('activity_skus') for pid, row in _rows(detail).items()
                if pid not in params.product_ids}
        stable = [[detail.get(key) for key in _STABLE], rows]
    return hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _same_window(params, begin, end):
    return (begin is not None and params.claimed_at <= begin <= params.stopped_at
            and end == begin + params.duration_days * 86400)


async def _created_id(host, session, params):
    # A lost create reply has no activity id. Never pick a name alone, or
    # infer uniqueness from a partial page. The detail is checked separately.
    gift = params.promotion_type == 'newcomer_gift'
    listing = _gift_list if gift else _sd_list
    query = params.model_copy(update={'page': 1, 'page_size': 100})
    page = await listing(host, session, query)
    rows = page['items']
    if gift:
        for number in range(2, min(100, math.ceil(page['total'] / query.page_size)) + 1):
            more = await listing(host, session, query.model_copy(update={'page': number}))
            if more['total'] != page['total'] or not more['items']:
                _fail('MARKETING_RESULT_UNKNOWN', '活动列表已变化')
            rows.extend(more['items'])
    if len(rows) != page['total'] or len({row['activity_id'] for row in rows}) != len(rows):
        _fail('MARKETING_RESULT_UNKNOWN', '活动列表不完整，暂不自动确认')
    matches = [row for row in rows if row['name'] == params.title
               and _same_window(params, row['start_time'], row['end_time'])]
    if len(matches) != 1:
        _fail('MARKETING_RESULT_UNKNOWN', '没有唯一匹配的活动')
    return matches[0]['activity_id']


async def _verify_target(host, session, params):
    """Read-only, including when the creating workstation lost its response."""
    activity_id = params.activity_id or await _created_id(host, session, params)
    creating = params.check_operation == 'create'
    evidence = {'correlation_id': params.correlation_id, 'activity_id': activity_id,
                'check_operation': params.check_operation, 'promotion_type': params.promotion_type}
    if params.promotion_type == 'full_discount':
        detail = await _activity(host, session, activity_id)
        _rule(detail, params.discount_tenths)
        if not set(params.product_ids).issubset(_rows(detail)):
            _fail('ACTIVITY_MISMATCH')
        evidence.update(product_ids=params.product_ids, discount_tenths=params.discount_tenths)
    elif params.promotion_type == 'newcomer_gift':
        record, detail = await _gift_detail(host, session, activity_id)
        rule = detail['basic_rule']
        observed = {_id(row['product_id']): _number(row['allowance_info']['coupon_value'])
                    for row in detail['apply_products']}
        if (_number(record.get('status')) != 3 or any(
                observed.get(item.product_id) != item.amount_yuan * 100 for item in params.gift_products)):
            _fail('ACTIVITY_MISMATCH')
        evidence['gift_products'] = [item.model_dump() for item in params.gift_products]
        if creating:
            begin, end = _number(rule.get('activity_start_time')), _number(rule.get('activity_end_time'))
            if (record.get('apply_name') != params.title or not _same_window(params, begin, end)
                    or len(observed) != len(params.gift_products)
                    or _number(rule.get('deduction_discount_type')) != 0
                    or rule.get('renew_switch_on') is not params.renew_switch_on):
                _fail('ACTIVITY_MISMATCH')
            evidence.update(title=params.title, start_time=begin, end_time=end, renew_switch_on=params.renew_switch_on)
    else:
        detail = await _sd_detail(host, session, activity_id)
        products = detail['products']
        if params.check_operation == 'remove':
            if not products or not set(params.product_ids).isdisjoint(products):
                _fail('ACTIVITY_MISMATCH')
            evidence['absent_product_ids'] = params.product_ids
        else:
            if not _sd_verify_final(detail, params.discount_products) or any(
                    products[item.product_id]['skus'][sku.sku_id]['drift']
                    for item in params.discount_products for sku in item.skus):
                _fail('ACTIVITY_MISMATCH')
            evidence['discount_products'] = [item.model_dump() for item in params.discount_products]
        if creating:
            if (detail['name'] != params.title or not _same_window(params, detail['begin'], detail['end'])
                    or detail['mode'] != 'amount_off' or detail['renew']
                    or len(products) != len(params.discount_products)
                    or any(len(products[item.product_id]['skus']) != len(item.skus)
                           or any(products[item.product_id]['skus'][sku.sku_id]['cut'] != 100 for sku in item.skus)
                           for item in params.discount_products)):
                _fail('ACTIVITY_MISMATCH')
            evidence.update(title=detail['name'], start_time=detail['begin'], end_time=detail['end'])
    if params.preserved_sha256:
        observed_hash = _preserved_digest(params, detail)
        if observed_hash != params.preserved_sha256:
            _fail('ACTIVITY_MISMATCH', '原活动规则或其他商品仍不一致')
        evidence['preserved_sha256'] = observed_hash
    return evidence


async def execute(host, task):
    try:
        params = MarketingInput.model_validate(task.input)
        if task.result_delivery != 'operations_direct' or len(task.local_shops) != 1:
            _fail('MARKETING_VALIDATION_FAILED', '请选择一个工作站店铺')
        shop = task.local_shops[0]
        if shop.platform != 'douyin' or not shop.platform_shop_id:
            _fail('MARKETING_VALIDATION_FAILED', '本机店铺映射无效')
        try:
            session = await host.read_session(shop.local_shop_id, shop.platform_shop_id)
        except Exception:
            _fail('SESSION_INVALID', '本机店铺会话不可用')
        try:
            if not await host.verify_marketing_identity(session, shop.platform_shop_id):
                _fail('SHOP_MISMATCH', '店铺身份无法确认')
        except SkillExecutionError:
            raise
        except Exception:
            _fail('PLATFORM_READ_FAILED', '店铺身份暂不可用')
        if params.promotion_type == 'product_coupon':
            result = await _coupon(host, session, params, shop.platform_shop_id)
        elif params.operation == 'verify':
            result = await _verify_target(host, session, params)
        elif params.promotion_type == 'single_discount':
            result = await {'list': _sd_list, 'create': _sd_create, 'add': _sd_add,
                            'remove': _sd_remove}[params.operation](host, session, params)
        elif params.promotion_type == 'newcomer_gift':
            result = await {'list': _gift_list, 'create': _gift_create,
                            'add': _gift_add}[params.operation](host, session, params)
        else:
            result = await (_list(host, session, params) if params.operation == 'list' else _add(host, session, params))
        return ExecutionResult(status=ExecutionStatus.SUCCESS, result={
            'kind': SKILL_ID, 'operation': params.operation, 'platform_shop_id': shop.platform_shop_id, 'data': result})
    except ValidationError:
        return ExecutionResult(status=ExecutionStatus.FAILED, error_code='MARKETING_VALIDATION_FAILED',
                               error_message='营销任务参数无效')
    except SkillExecutionError as error:
        return ExecutionResult(status=ExecutionStatus.FAILED, error_code=error.code, error_message=error.message)
