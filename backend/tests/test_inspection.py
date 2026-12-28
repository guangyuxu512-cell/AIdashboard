"""Source-independent reads. All inputs are synthetic."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import event as listen

from app.core.config import get_settings
from app.core.database import get_database_session
from app.main import create_app
from app.modules.access.auth import get_human_principal
from app.modules.access.contracts import HumanPrincipal
from app.modules.access.dependencies import get_super_account
from app.modules.api_tokens.catalog import permissions_catalog
from app.modules.reporting import inspection
from app.modules.reporting.api import get_operations_inspection
from app.modules.reporting.exceptions import ReportingUnavailable
from app.modules.reporting.inspection_operations import OperationsInspection
from app.modules.reporting.log_service import LogService
from app.modules.workers.watchdog_contract import WatchdogOverview
from app.siyu_log_agent import LogRecord
from tests.test_reporting_logs import event, store

PATH = '/api/v1/reporting/inspection'


def upstream(day):
    return dict(schemaVersion='1.0', asOf=int(datetime.now(UTC).timestamp()), day=day,
                ledger=dict(openCount=0, groups=[]), queues=[],
                imageSearch=dict(status='live', observedAt=1, slots=[
                    dict(shopId='42', slot=1, state='no_product', cooldownUntil=None)]),
                selection=dict(schedulerEnabled=True, enabledCount=0, dueCount=0, plans=[], counts={}, runs=[]))


@pytest.fixture
def api(monkeypatch, store):
    factory, _ = store
    monkeypatch.setattr(inspection, 'get_reporting_factory', lambda: factory)
    monkeypatch.setattr(inspection, '_devices', lambda *_: [])
    settings = get_settings()
    monkeypatch.setattr(settings, 'reporting_logs_enabled', True)
    monkeypatch.setattr(settings, 'reporting_execution_logs_enabled', True)
    monkeypatch.setattr(settings, 'operations_selection_origin', 'https://center.example.test')
    monkeypatch.setattr(settings, 'operations_inspection_token', SecretStr('internal-read-only'))
    app = create_app()
    app.dependency_overrides[get_database_session] = object
    actor = HumanPrincipal(user_id=uuid4(), display_name='reader', api_token_id=uuid4())
    app.dependency_overrides[get_human_principal] = lambda: actor
    app.dependency_overrides[get_super_account] = lambda: SimpleNamespace(is_super_account=True)
    calls = []
    def serve(req):
        assert req.method == 'GET' and req.url.host == 'center.example.test'
        assert req.headers['authorization'] == 'Bearer internal-read-only'
        calls.append(req.url)
        if req.url.path == PATH:
            return httpx.Response(200, json=upstream(req.url.params['day']))
        assert req.url.path == PATH + '/ledger'
        return httpx.Response(200, json=dict(schemaVersion='1.0', asOf=1, items=[], nextCursor=None))
    app.dependency_overrides[get_operations_inspection] = lambda: OperationsInspection(
        settings, transport=httpx.MockTransport(serve))
    return TestClient(app), calls


def test_permission_and_no_implicit_elevation(api):
    client, _ = api
    assert TestClient(create_app()).get(PATH).status_code == 401
    grants = [p for p in permissions_catalog(client.app) if p['id'] == 'GET ' + PATH]
    assert len(grants) == 1 and not grants[0]['team_scoped']
    client.app.dependency_overrides[get_human_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name='scoped', api_token_id=uuid4(), api_team_ids=(uuid4(),))
    assert client.get(PATH).status_code == 403
    assert client.post(PATH).status_code == 405


def test_all_sources_and_unchanged_log_to_ledger_links(api, store):
    client, calls = api
    factory, token = store
    device, task, ledger = uuid4(), uuid4(), uuid4()
    occurred = datetime.now(UTC) - timedelta(minutes=1)
    def record(**kw):
        return LogRecord.model_validate(event(occurredAt=occurred, **kw))
    with factory() as db:
        service = LogService(db)
        service.device(record(source='workstation',category='runtime',eventType='execution.ok',
            taskId=task,step='marketing',shopId='42'),device)
        service.device(record(source='siyu-manager',category='runtime',eventType='manager.quit',step='workstation'),device)
        service.device(record(source='listing-tool',category='runtime',eventType='execution.pending',
            step='submit',reason='unconfirmed',level='warning'),device)
        service.submit(record(source='douyin-collector',category='runtime',eventType='execution.ok',
            step='session',area='collection',windowId=uuid4().hex,softwareVersion='1.2.3'),token)
        anchor = record(source='operations-center', taskId=task, ledgerTaskId=ledger, area='products',
                        objectType='product',objectId='123456789',eventType='ledger.observe',shopId='42')
        service.submit(anchor,token)
        assert service.submit(anchor,token).duplicate
    statements = []
    listen.listen(factory.kw['bind'], 'before_cursor_execute', lambda conn, cur, stmt, *a:statements.append(stmt.split()[0]))
    result = client.get(PATH)
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    overview = result.json()
    assert overview['coverage'] == 'complete' and overview['gaps'] == {}
    assert len(overview['logs']['items']) == 1 and sum(s['records'] for s in overview['logs']['summary']) == 5
    assert overview['operations']['imageSearch']['slots'][0]['state'] == 'no_product'
    assert len(calls) == 1 and 'internal-read-only' not in result.text
    ids = set()
    params = {'view':'logs','limit':2,'start':overview['logs']['start'],'end':overview['logs']['end']}
    for _ in range(3):
        page = client.get(PATH,params=params).json()['logs']
        ids.update(o['event']['eventId'] for o in page['items'])
        params['cursor'] = page.get('nextCursor')
    assert len(ids) == 5 and not params['cursor']
    linked = client.get(PATH,params={'view':'logs','ledgerTaskId':ledger}).json()['logs']['items']
    assert {item['event']['source'] for item in linked} == {'operations-center','workstation'}
    assert all(item['event']['ledgerTaskId'] == str(ledger) for item in linked)
    assert len(calls) == 1 and set(statements) == {'SELECT'}
    assert client.get(PATH,params={'view':'ledger','ledgerTaskId':ledger}).json()['ledger']['items'] == []
    assert calls[-1].params['ledgerTaskId'] == str(ledger)


def test_log_history_pages_never_recount_or_request_live_data(api, store):
    client, calls = api
    factory, token = store
    now = datetime.now(UTC)
    with factory() as db:
        for hours in (1, 2, 3):
            LogService(db).submit(LogRecord.model_validate(event(occurredAt=now-timedelta(hours=hours))), token)
    queries = []
    listen.listen(factory.kw['bind'], 'before_cursor_execute', lambda conn, cur, stmt, *args: queries.append(stmt))
    params = dict(view='logs', limit=1)
    seen = set()
    for _ in range(3):
        page = client.get(PATH, params=params).json()['logs']
        assert 'summary' not in page
        seen.add(page['items'][0]['event']['eventId'])
        params.update(start=(now-timedelta(days=365)).isoformat(), end=now.isoformat(), cursor=page.get('nextCursor'))
    assert len(seen) == 3 and not params['cursor'] and not calls
    assert len(queries) == 3 and all('count(' not in q.lower() and 'LIMIT' in q for q in queries)


def test_recheck_exact_device_shop_attempt_step_and_time(api,store):
    client, _ = api
    device, attempt = uuid4(), uuid4()
    start = datetime.now(UTC) - timedelta(minutes=1)
    with store[0]() as db:
        service = LogService(db)
        def add(kind, offset, shop='42', step='selection', dev=device, aid=attempt, reason=None):
            body = event(source='workstation',category='runtime',occurredAt=start+timedelta(seconds=offset),
                         eventType='execution.'+kind,attemptId=aid,shopId=shop,step=step,reason=reason)
            service.device(LogRecord.model_validate(body),dev)
        add('pending',2,reason='network')
        add('ok',1)
        add('ok',3,shop='43')
        add('ok',3,dev=uuid4())
        add('ok',3,aid=uuid4())
        add('ok',3,step='session')
        add('ack',4)
        add('pending',5,step='skill',reason='missing_data')
        add('pending',6,step='receipt',reason='missing_data')
        first = client.get(PATH).json()['logs']['items']
        assert len(first) == 3 and not any(r.get('recoveredAt') for r in first)
        assert [r['event']['step'] for r in first if r['catalogEmpty']] == ['skill']
        add('ok',7)
    second = client.get(PATH).json()['logs']['items']
    assert [r['event']['step'] for r in second if r.get('recoveredAt')] == ['selection']


@pytest.mark.parametrize('status,expected', [(403,'forbidden'),(307,'unavailable'),(503,'unavailable'),
                                           (200,'invalid_response'),(0,'timeout')])
def test_partial_does_not_silently_turn_into_empty_or_leak(api,status,expected):
    client, _ = api
    def serve(req):
        if not status:
            raise httpx.ReadTimeout('private')
        return httpx.Response(status, json={'body':'private'}, headers={'Location':'https://elsewhere.invalid'})
    client.app.dependency_overrides[get_operations_inspection] = lambda: OperationsInspection(
        get_settings(), transport=httpx.MockTransport(serve))
    response = client.get(PATH)
    data = response.json()
    assert response.status_code == 200 and 'private' not in response.text
    assert data['coverage'] == 'partial' and data['gaps'] == {'operations':expected}
    assert 'operations' not in data and 'logs' in data


def test_unavailable_reporting_and_invalid_filters(api,monkeypatch):
    client, calls = api
    for params in ({'view':'ledger','cursor':'bad'},{'cursor':'bad'},{'start':'2026-01-01'},
                   {'view':'logs','objectId':'x'},{'view':'ledger','source':'workstation'},{'limit':0},
                   {'view':'logs','start':'2026-06-01T00:00:00Z','end':'2026-01-01T00:00:00Z'}):
        assert client.get(PATH,params=params).status_code == 422
    def down():
        raise ReportingUnavailable()
    monkeypatch.setattr(inspection,'get_reporting_factory',down)
    count = len(calls)
    result = client.get(PATH).json()
    assert len(calls) == count+1 and set(result['gaps']) == {'activity','logs','settled'}
    assert 'logs' not in result and 'operations' in result
    monkeypatch.setattr(get_settings(),'operations_inspection_token',None)
    assert client.get(PATH,params={'view':'ledger'}).json()['gaps'] == {'ledger':'not_configured'}
    assert len(calls) == count+1


def test_archived_device_and_stale_snapshot(monkeypatch):
    device = uuid4()
    shop = SimpleNamespace(platform_shop_id='42',shop_name='synthetic',session_status='valid',
                           compass_session_status='valid',status_observed_at=None,compass_status_observed_at=None)
    row = SimpleNamespace(device_id=device,available=False,shops=[shop],last_discovered_at=None)
    from app.modules.workers import watchdog_service
    repo = SimpleNamespace(list_all_for_actor=lambda **k:[SimpleNamespace(enabled=False), SimpleNamespace(enabled=True)])
    service = inspection.DeviceService(None, repository=repo)
    monkeypatch.setattr(inspection,'DeviceService',lambda _: service)
    monkeypatch.setattr(service,'_shop_overview',lambda *args:[row])
    monkeypatch.setattr(service,'workstation_runtime_reads',lambda devices:{})
    def watchdog(session,devices):
        assert len(devices)==1 and devices[0].enabled
        return [WatchdogOverview(device_id=device,device_name='mac',device_enabled=True,connection_status='offline',
            items=[dict(kind='process',name='old',id='mac-station',state='running')])]
    monkeypatch.setattr(watchdog_service,'watchdog_overview',watchdog)
    current, = inspection._devices(None,None)
    assert current.shops[0].session == current.shops[0].compass == 'unknown'
    assert current.programs is None
