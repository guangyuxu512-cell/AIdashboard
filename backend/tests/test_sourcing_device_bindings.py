from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.database import get_database_session
from app.modules.api_tokens.api import require_human_administrator
from app.modules.devices.api import get_device_service, router


def test_sourcing_bindings_require_human_administrator():
    app = FastAPI()
    app.include_router(router)
    def denied():
        raise HTTPException(status_code=403)
    app.dependency_overrides[require_human_administrator] = denied
    app.dependency_overrides[get_database_session] = lambda: object()
    app.dependency_overrides[get_device_service] = lambda: object()
    api = TestClient(app)
    assert api.get('/api/v1/devices/sourcing-bindings').status_code == 403
    assert api.put(f'/api/v1/devices/sourcing-bindings/{uuid4()}', json={'device_id':str(uuid4()), 'host_name':'PC'}).status_code == 403


def test_sourcing_binding_contract_rejects_extra_data_and_non_uuid():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_human_administrator] = lambda: object()
    app.dependency_overrides[get_database_session] = lambda: object()
    app.dependency_overrides[get_device_service] = lambda: object()
    api = TestClient(app)
    installation = uuid4()
    assert api.put(f'/api/v1/devices/sourcing-bindings/{installation}',
                   json={'device_id':str(uuid4()), 'host_name':'PC', 'cookie':'synthetic'}).status_code == 422
    assert api.put('/api/v1/devices/sourcing-bindings/not-a-uuid', json={'device_id':str(uuid4()), 'host_name':'PC'}).status_code == 422
