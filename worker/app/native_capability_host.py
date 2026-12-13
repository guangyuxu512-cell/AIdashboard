"""RPA-owned skill host: executes signed skills but never claims tasks or sends receipts.

The parent owns polling, leases, persistence and shutdown. This process owns only
the existing verified skill runtime, the local session bridge and signer client.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
from typing import Any

from app.capability_host import CapabilityHost
from app.capability_runtime import CapabilityRuntime
from app.capability_updates import CapabilityUpdater
from app.client import WorkerApiClient
from app.config import get_settings
from app.contracts import WorkerTask
from app.release_trust import packaged_capability_public_key
from app.rpa_release_trust import signed_rpa_helper_digests
from app.rpa_session_bridge import RpaAutoBridge, default_rpa_data_directory
from app.shop_session_health import ShopSessionHealth
from app.skills import registry


MAX_REQUEST_BYTES = 128 * 1024
MAX_RESULT_BYTES = 10 * 1024 * 1024
MAX_REPLY_BYTES = 14 * 1024 * 1024
MAX_IN_FLIGHT = 5
SKILLS = frozenset({'douyin.compass_selection', 'douyin.merchant_products', 'douyin.marketing'})
_REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')


def _timeout_seconds(task) -> int:
    # Marketing performs several verified reads around one write. Warehouse
    # online polls the platform audit for up to 30 minutes, so online/offline
    # need headroom beyond that; merchant list keeps the short read timeout.
    if task.skill_id == 'douyin.marketing':
        return 300
    if (task.skill_id == 'douyin.merchant_products'
            and isinstance(task.input, dict)
            and task.input.get('operation') in ('online', 'offline')):
        return 35 * 60
    return 120


class NativeCapabilityHost:
    def __init__(self, runtime: CapabilityRuntime, updater: CapabilityUpdater, client: WorkerApiClient,
                 bridge=None, health=None):
        self.runtime, self.updater, self.client = runtime, updater, client
        self.running = 0
        self.syncing = False
        self.bridge, self.health = bridge, health
        self.health_running = False

    async def handle(self, request: Any) -> dict:
        if not isinstance(request, dict):
            return {'id': None, 'ok': False, 'error': 'REQUEST_INVALID'}
        identifier = request.get('id')
        if not isinstance(identifier, str) or not _REQUEST_ID.fullmatch(identifier):
            return {'id': None, 'ok': False, 'error': 'REQUEST_INVALID'}
        operation = request.get('action')
        try:
            if operation == 'sync' and set(request) == {'id', 'action'}:
                if self.running or self.syncing or self.health_running:
                    return {'id': identifier, 'ok': False, 'error': 'CAPABILITY_HOST_BUSY'}
                self.syncing = True
                try:
                    await self.updater.sync_when_idle(self.client, idle=True, validate_entry=self.runtime.validate_entry)
                    self.runtime.refresh()
                    return {'id': identifier, 'ok': True}
                finally:
                    self.syncing = False
            if operation == 'list' and set(request) == {'id', 'action'}:
                self.runtime.refresh()
                return {'id': identifier, 'ok': True, 'skills': [
                    {'skill_id': item.skill_id, 'version': item.version}
                    for item in self.runtime.descriptors() if item.skill_id in SKILLS]}
            if operation == 'health' and set(request) == {'id', 'action', 'task'}:
                target = request['task']
                if (self.health is None or self.bridge is None or self.health_running or self.syncing
                        or not isinstance(target, dict) or set(target) != {'local_shop_id', 'platform_shop_id', 'revision'}
                        or any(not isinstance(target[key], str) or not target[key] or len(target[key]) > 160
                               for key in ('local_shop_id', 'platform_shop_id', 'revision'))
                        or not re.fullmatch(r'(?:missing|[0-9a-f]{64})', target['revision'])):
                    raise ValueError('invalid health request')
                self.health_running = True
                try:
                    inventory = await self.bridge.list_shops()
                    self.health.set_installation(inventory.installation_id)
                    shop = next((s for s in inventory.shops if s.local_shop_id == target['local_shop_id']
                                 and s.platform_shop_id == target['platform_shop_id']), None)
                    if shop is None or (shop.session_revision or 'missing') != target['revision']:
                        raise ValueError('shop snapshot changed')
                    missing = not shop.session_stored and target['revision'] == 'missing'
                    if not missing:
                        excluded = frozenset(s.platform_shop_id for s in inventory.shops
                                             if s.platform_shop_id and s.platform_shop_id != shop.platform_shop_id)
                        due = self.health.due(inventory.shops, excluded_platform_ids=excluded)
                        if due is not None and due.local_shop_id == shop.local_shop_id:
                            await self.health.check(due)
                    return {'id': identifier, 'ok': True, 'observation': {
                        'local_shop_id': shop.local_shop_id, 'platform_shop_id': shop.platform_shop_id,
                        'revision': target['revision'], 'missing': missing, **self.health.report(shop)}}
                finally:
                    self.health_running = False
            if operation == 'run' and set(request) == {'id', 'action', 'task'}:
                task = WorkerTask.model_validate(request['task'])
                if task.result_delivery != 'operations_direct' or task.skill_id not in SKILLS:
                    raise ValueError('unsupported task')
                if self.syncing or self.running >= MAX_IN_FLIGHT:
                    return {'id': identifier, 'ok': False, 'error': 'CAPABILITY_HOST_BUSY'}
                self.running += 1
                try:
                    result = await asyncio.wait_for(self.runtime.execute(task),
                                                    timeout=_timeout_seconds(task))
                    body = result.model_dump_json().encode('utf-8')
                    if len(body) > MAX_RESULT_BYTES:
                        raise ValueError('result too large')
                    # Keep the original JSON bytes. Parsing large platform integers
                    # in the Node parent would silently change their value.
                    return {'id': identifier, 'ok': True, 'body_base64': base64.b64encode(body).decode('ascii')}
                finally:
                    self.running -= 1
        except asyncio.TimeoutError:
            return {'id': identifier, 'ok': False, 'error': 'CAPABILITY_TIMEOUT'}
        except Exception:
            # No exception text, credential, platform response or signed URL is logged.
            return {'id': identifier, 'ok': False, 'error': 'CAPABILITY_UNAVAILABLE'}
        return {'id': identifier, 'ok': False, 'error': 'REQUEST_INVALID'}


async def serve(host: NativeCapabilityHost, source, sink) -> None:
    active: set[asyncio.Task] = set()
    output_lock = asyncio.Lock()

    async def reply(request, forced=None):
        result = forced if forced is not None else await host.handle(request)
        try:
            data = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
            if len(data) > MAX_REPLY_BYTES:
                raise ValueError('reply too large')
        except (ValueError, TypeError, RecursionError):
            data = json.dumps({'id': request.get('id') if isinstance(request, dict) else None,
                               'ok': False, 'error': 'CAPABILITY_RESULT_INVALID'}).encode('utf-8')
        async with output_lock:
            sink.write(data + b'\n')
            sink.flush()

    try:
        while True:
            line = await asyncio.to_thread(source.readline, MAX_REQUEST_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_REQUEST_BYTES or not line.endswith(b'\n'):
                break
            try:
                request = json.loads(line)
            except (ValueError, UnicodeError, RecursionError):
                request = None
            if isinstance(request, dict) and request.get('action') in ('run', 'health'):
                task = asyncio.create_task(reply(request))
                active.add(task)
                task.add_done_callback(active.discard)
            elif isinstance(request, dict) and request.get('action') == 'sync' and active:
                identifier = request.get('id')
                if not isinstance(identifier, str) or not _REQUEST_ID.fullmatch(identifier):
                    identifier = None
                await reply(request, {'id': identifier, 'ok': False, 'error': 'CAPABILITY_HOST_BUSY'})
            else:
                await reply(request)
    finally:
        # The pipe belongs to RPA; a crashed parent must not leave work running.
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        await host.client.close()


def main() -> int:
    try:
        settings = get_settings()
        public_key = packaged_capability_public_key()
        if public_key is None:
            return 2
        updater = CapabilityUpdater(settings.runtime_root.resolve() / 'workstation-capability-packages', public_key, 1)
        client = WorkerApiClient(settings)
        rpa_data = default_rpa_data_directory()
        bridge = RpaAutoBridge(rpa_data, lambda: updater.trusted_rpa_digests()
                               | signed_rpa_helper_digests(rpa_data, public_key))
        runtime = CapabilityRuntime(updater, CapabilityHost(settings.device_id, client, bridge),
                                    reserved_ids=[item.skill_id for item in registry.descriptors()])
        asyncio.run(serve(NativeCapabilityHost(runtime, updater, client, bridge, ShopSessionHealth(bridge)),
                          sys.stdin.buffer, sys.stdout.buffer))
        return 0
    except Exception:
        return 2
