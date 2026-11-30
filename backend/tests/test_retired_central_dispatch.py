import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.main import create_app
from app.modules.tasks.api import get_task_authorized_actor, get_task_service
from app.modules.tasks.exceptions import CentralDispatchRetiredError
from app.modules.tasks.schemas import TaskCreate
from app.modules.tasks.service import TaskService
from app.modules.workers.precheck_api import _service, require_precheck_application
from app.modules.workers.precheck_contract import PrecheckSubmission
from app.modules.workers.precheck_service import WorkerPrecheckService


def _settings():
    return Settings(_env_file=None, central_task_dispatch_retired=True,
                    application_worker_precheck_enabled=True)


def _precheck():
    return PrecheckSubmission.model_validate({'kind': 'douyin.category_schema',
        'context': {'product_id': 'synthetic', 'revision': 1, 'attempt': 1},
        'input': {'category_id': '123', 'title': 'synthetic'}})


def test_retired_dispatch_rejects_new_manual_and_scheduled_tasks():
    session, repo, actor = Mock(), Mock(), Mock()
    actor.require_team_id.return_value = uuid4()
    service = TaskService(session, repository=repo, settings=_settings())
    body = TaskCreate(target_device_id=uuid4(), skill_id='system.rpa_inventory_diagnostic', input={})
    with pytest.raises(CentralDispatchRetiredError):
        service.create(body, actor)
    with pytest.raises(CentralDispatchRetiredError):
        service.create_for_schedule(body, team_id=uuid4(), created_by_user_id=None)
    repo.add.assert_not_called()
    session.commit.assert_not_called()


def test_retired_dispatch_replays_matching_existing_selection_task():
    session, repo, actor, authorizer = Mock(), Mock(), Mock(), Mock()
    team_id, actor.user_id = uuid4(), uuid4()
    actor.require_team_id.return_value = team_id
    body = TaskCreate(target_device_id=uuid4(), skill_id='douyin.compass_selection',
                      input={'correlation_id': str(uuid4())})
    digest = hashlib.sha256(json.dumps(body.model_dump(mode='json'), ensure_ascii=False,
        sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
    task = SimpleNamespace(team_id=team_id, created_by_user_id=actor.user_id,
                           input_json={'_operations_request_hash': digest})
    session.scalar.return_value = task
    service = TaskService(session, repository=repo, settings=_settings(),
                          team_authorization_service=authorizer)
    assert service.create(body, actor) is task
    repo.add.assert_not_called()
    authorizer.require_execution_resources.assert_called_once()


def test_retired_precheck_rejects_new_but_replays_existing_receipt():
    session, request = Mock(), _precheck()
    grant = SimpleNamespace(client_id='product', all_precheck_devices=True, excluded_precheck_devices=())
    service = WorkerPrecheckService(session, Mock(), _settings())
    service._grant = lambda _: grant
    service._require_allowed_context = lambda *_: None
    session.get.return_value = None
    with pytest.raises(CentralDispatchRetiredError):
        service.submit(object(), request)
    session.add.assert_not_called()

    request_data = {'kind': request.kind, 'input': request.input.model_dump(mode='json', exclude_defaults=True)}
    digest = hashlib.sha256(json.dumps(request_data, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode('utf-8')).hexdigest()
    task = SimpleNamespace(task_id=uuid4(), target_device_id=uuid4(), status='success',
                           input_json={'local_shop_id': 'local', 'platform_shop_id': 'shop'})
    record = SimpleNamespace(request_hash=digest, task_id=task.task_id)
    session.get.side_effect = [record, task]
    assert service.submit(object(), request) is task
    session.add.assert_not_called()


def test_http_reports_retirement_and_keeps_status_routes():
    app = create_app()
    actor = Mock()
    actor.require_team_id.return_value = uuid4()
    service = TaskService(Mock(), repository=Mock(), settings=_settings())
    precheck = Mock()
    precheck.submit.side_effect = CentralDispatchRetiredError()
    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_task_authorized_actor] = lambda: actor
    app.dependency_overrides[get_task_service] = lambda: service
    app.dependency_overrides[require_precheck_application] = lambda: object()
    app.dependency_overrides[_service] = lambda: precheck
    client = TestClient(app)
    response = client.post('/api/v1/tasks', json={'target_device_id': str(uuid4()),
        'skill_id': 'system.rpa_inventory_diagnostic', 'input': {}})
    assert response.status_code == 410 and response.json()['code'] == 'CENTRAL_DISPATCH_RETIRED'
    response = client.post('/internal/applications/v1/worker-prechecks', json=_precheck().model_dump(mode='json'))
    assert response.status_code == 410 and response.json()['code'] == 'CENTRAL_DISPATCH_RETIRED'
    paths = app.openapi()['paths']
    assert '/api/v1/worker/heartbeat' in paths
    assert '/internal/applications/v1/worker-prechecks/device-shops' in paths
    assert '/internal/applications/v1/worker-prechecks/inflight' in paths
