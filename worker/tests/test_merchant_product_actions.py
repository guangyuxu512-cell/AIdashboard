import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.capability_host import CapabilityHost
from app.contracts import ExecutionStatus
from test_merchant_products_capability import capability, task


PID = '3857148253653041799'


def command(op='relist', **extras):
    result = task(delivery='operations_direct')
    result.input = {'correlation_id':str(uuid4()), 'operation':op, 'product_id':PID, **extras}
    return result


class ProductBridge:
    def __init__(self, receipt):
        self.calls = []
        self.receipt = receipt

    async def merchant_product_action(self, request):
        self.calls.append(request)
        if isinstance(self.receipt, Exception):
            raise self.receipt
        return self.receipt


def execute(bridge, request):
    return asyncio.run(capability.execute(CapabilityHost(uuid4(), None, bridge), request))


@pytest.mark.parametrize('op,before,after', [('relist','offline','on_sale'), ('delist','on_sale','offline'),
                                            ('delete','offline','deleted')])
def test_product_change_verified_result(op, before, after):
    data = {'product_id':PID, 'before':before, 'after':after}
    bridge = ProductBridge({'platform_shop_id':'123', **data})
    req = command(op, **({'confirm_delete_id': PID} if op == 'delete' else {}))
    result = execute(bridge, req)
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result == {'kind':capability.SKILL_ID,'operation':op,'platform_shop_id':'123','data':data}
    assert bridge.calls == [{'type':'merchant_product_action', 'localShopId':'local-a',
        'expectedPlatformShopId':'123','productId':PID,'operation':op,'confirmDeleteId': PID if op=='delete' else '',
        'correlationId':req.input['correlation_id'], 'leaseUntil':req.lease_until.isoformat()}]


def test_write_permissions_are_never_inferred_from_page_input():
    bridge = ProductBridge(None)
    for req in (command('delete'), command('delete', confirm_delete_id='19'), command('relist', confirm_delete_id=PID),
                command('delete', confirm_delete_id=PID, delete_forever=True), command('bulk'), command(page=0),
                command(product_id=int(PID)), command(product_ids=[PID]), command('list'),
                command().model_copy(update={'direct_attempt':2}), task(operation='relist'),
                command().model_copy(update={'result_delivery':'operations', 'direct_attempt':None})):
        assert execute(bridge,req).error_code == 'SKILL_INPUT_INVALID'
    old = datetime.now(UTC)-timedelta(minutes=1)
    assert execute(bridge,command().model_copy(update={'lease_until':old})).error_code == 'PRODUCT_LEASE_EXPIRED'
    assert not bridge.calls
    assert execute(None,command()).error_code == 'PRODUCT_ACTION_UNAVAILABLE'


@pytest.mark.parametrize('receipt', [TimeoutError('private example'), None, {}, {'code':0},
    {'product_id':PID,'platform_shop_id':'456','before':'offline','after':'on_sale'},
    {'product_id':'22','platform_shop_id':'123','before':'offline','after':'on_sale'},
    {'product_id':PID,'platform_shop_id':'123','before':'offline','after':'offline'},
    {'not_submitted':'untrusted'}])
def test_lost_or_inconsistent_receipt_is_unknown_and_not_retried(receipt):
    bridge = ProductBridge(receipt)
    result = execute(bridge,command())
    assert result.error_code == 'PRODUCT_ACTION_UNKNOWN'
    assert 'private example' not in result.model_dump_json()
    assert len(bridge.calls) == 1


def test_not_submitted_is_distinct_from_unknown():
    bridge = ProductBridge({'not_submitted':'PRODUCT_STATE_MISMATCH'})
    assert execute(bridge,command()).error_code == 'PRODUCT_STATE_MISMATCH'
    assert len(bridge.calls) == 1
