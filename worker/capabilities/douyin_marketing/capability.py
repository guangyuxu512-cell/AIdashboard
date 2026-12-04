"""Manage products in existing discount and newcomer-gift activities."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.contracts import ExecutionResult, ExecutionStatus
from app.skills.sdk import BusinessSkillInput, SkillExecutionError


SKILL_ID = 'douyin.marketing'
ProductId = Annotated[str, Field(pattern=r'^[0-9]{1,32}$', strict=True)]


class GiftProduct(BaseModel):
    model_config = ConfigDict(extra='forbid')
    product_id: ProductId
    # The platform uses fen; keep the whole-yuan input exactly representable in JSON.
    amount_yuan: int = Field(ge=1, le=90071992547409, strict=True)


class MarketingInput(BusinessSkillInput):
    correlation_id: str = Field(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
    operation: Literal['list', 'add']
    promotion_type: Literal['full_discount', 'newcomer_gift'] = 'full_discount'
    page: int = Field(default=1, ge=1, le=100, strict=True)
    page_size: int = Field(default=20, ge=1, le=100, strict=True)
    activity_id: ProductId | None = None
    discount_tenths: int | None = Field(default=None, ge=1, le=99, strict=True)
    product_ids: list[ProductId] = Field(default_factory=list, max_length=50)
    gift_products: list[GiftProduct] = Field(default_factory=list, max_length=50)

    @field_validator('product_ids')
    @classmethod
    def distinct_products(cls, values):
        if len(values) != len(set(values)):
            raise ValueError('duplicate products')
        return values

    @model_validator(mode='after')
    def operation_fields(self):
        if self.operation == 'list':
            if (self.discount_tenths is not None or self.product_ids or self.gift_products
                    or (self.promotion_type == 'full_discount' and self.activity_id is not None)):
                raise ValueError('unexpected list parameters')
        elif self.promotion_type == 'full_discount':
            if self.activity_id is None or self.discount_tenths is None or not self.product_ids or self.gift_products:
                raise ValueError('missing add parameters')
        elif (self.activity_id is None or self.discount_tenths is not None or self.product_ids or not self.gift_products
              or len({item.product_id for item in self.gift_products}) != len(self.gift_products)):
            raise ValueError('invalid newcomer gift parameters')
        return self


INPUT_SCHEMA = MarketingInput.model_json_schema(mode='validation')
_PROJECTED = ('product_id', 'name', 'img', 'stock_num', 'max_price', 'min_price', 'channel_id', 'channel_type')
_STABLE = ('activity_id', 'activity_type', 'activity_name', 'start_time', 'end_time', 'discount_type',
           'enable_use_coupon', 'discounts')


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
    try:
        status, payload = await host.marketing_request(local_session, operation, data)
    except Exception as error:
        code = getattr(error, 'code', None)
        if code in {'SIGNER_UNAVAILABLE', 'SIGNER_AUTH_FAILED', 'SIGNER_INPUT_INVALID', 'SIGNER_UNCONFIGURED'}:
            _fail('SIGNER_UNAVAILABLE', '签名服务暂不可用')
        if isinstance(error, ValueError) and str(error) == 'BODY_TOO_LARGE':
            _fail('BODY_TOO_LARGE', '活动商品过多，签名正文超过上限')
        _fail('MARKETING_RESULT_UNKNOWN' if operation in {'update', 'gift_update'} else 'PLATFORM_READ_FAILED')
    if (status != 200 or not isinstance(payload, dict) or type(payload.get('code')) not in (int, str)
            or str(payload.get('code')) != '0'):
        _fail('MARKETING_RESULT_UNKNOWN' if operation in {'update', 'gift_update'}
              else 'PREFLIGHT_REJECTED' if operation in {'check', 'gift_check'} else 'PLATFORM_READ_FAILED')
    return payload.get('data')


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
    await _request(host, session, 'update', {'full_discount_activity': candidate})
    try:
        final = await _activity(host, session, params.activity_id)
        final_rows = _rows(final)
        if (not _same_rules(original, final) or len(final_rows) != before_count + len(missing)
                or not set(existing).issubset(final_rows) or not set(missing).issubset(final_rows)
                or any(existing[key].get('activity_skus') != final_rows[key].get('activity_skus') for key in existing)):
            _fail('MARKETING_RESULT_UNKNOWN', '活动更新后需要人工核对')
    except SkillExecutionError:
        _fail('MARKETING_RESULT_UNKNOWN', '活动更新后需要人工核对')
    return {'activity_id': params.activity_id, 'requested_product_ids': params.product_ids,
            'added_product_ids': missing, 'already_product_ids': already, 'before_count': before_count,
            'after_count': len(final_rows), 'preserved_originals': True}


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
    await _request(host, session, 'gift_update', {**common, 'apply_id': params.activity_id,
                   'full_shop_black_products': exclusions})
    try:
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
    except (SkillExecutionError, KeyError, TypeError, ValueError):
        _fail('MARKETING_RESULT_UNKNOWN', '新人礼金更新后需要人工核对')
    return {'activity_id': params.activity_id, 'requested_product_ids': list(desired),
            'product_amounts': [item.model_dump() for item in params.gift_products],
            'added_product_ids': added, 'updated_product_ids': changed, 'already_product_ids': already,
            'before_count': len(existing), 'after_count': len(final_rows), 'preserved_originals': True}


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
        if params.promotion_type == 'newcomer_gift':
            result = await (_gift_list(host, session, params) if params.operation == 'list' else _gift_add(host, session, params))
        else:
            result = await (_list(host, session, params) if params.operation == 'list' else _add(host, session, params))
        return ExecutionResult(status=ExecutionStatus.SUCCESS, result={
            'kind': SKILL_ID, 'operation': params.operation, 'platform_shop_id': shop.platform_shop_id, 'data': result})
    except ValidationError:
        return ExecutionResult(status=ExecutionStatus.FAILED, error_code='MARKETING_VALIDATION_FAILED',
                               error_message='营销任务参数无效')
    except SkillExecutionError as error:
        return ExecutionResult(status=ExecutionStatus.FAILED, error_code=error.code, error_message=error.message)
