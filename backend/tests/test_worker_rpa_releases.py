import base64
import hashlib
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.database import get_database_session
from app.modules.workers.auth import get_worker_principal
from app.modules.workers.base_update_api import build_base_update_router, build_rpa_update_router
from app.modules.workers.exceptions import WorkerAuthenticationError
from app.modules.workers.service import WorkerPrincipal


def make_client(root: Path | None) -> TestClient:
    app = FastAPI()
    app.include_router(build_base_update_router(root))
    app.include_router(build_rpa_update_router(root))

    def auth(authorization: str | None = Header(default=None)) -> WorkerPrincipal:
        if authorization != 'Bearer synthetic-device':
            raise HTTPException(status_code=401)
        return WorkerPrincipal(device_id=uuid4())

    app.dependency_overrides[get_worker_principal] = auth
    return TestClient(app)


def test_rpa_release_uses_separate_authenticated_directory(tmp_path):
    base = tmp_path / 'worker-base'
    rpa = tmp_path / 'rpa-app'
    for directory in (base, rpa):
        (directory / 'packages').mkdir(parents=True)
        (directory / 'manifest.sig').write_bytes(b's' * 64)
    (base / 'manifest.json').write_bytes(b'worker')
    (rpa / 'manifest.json').write_bytes(b'rpa')
    data = b'synthetic rpa package'
    digest = hashlib.sha256(data).hexdigest()
    (rpa / 'packages' / f'{digest}.zip').write_bytes(data)
    api = make_client(tmp_path)
    path = '/api/v1/worker/rpa-releases'
    assert api.get(f'{path}/manifest').status_code == 401
    assert api.get(f'{path}/blobs/{digest}').status_code == 401
    headers = {'Authorization': 'Bearer synthetic-device'}
    manifest = api.get(f'{path}/manifest', headers=headers)
    assert manifest.status_code == 200
    assert base64.b64decode(manifest.json()['manifest']) == b'rpa'
    assert manifest.headers['cache-control'] == 'no-store'
    blob = api.get(f'{path}/blobs/{digest}', headers=headers)
    assert blob.status_code == 200 and blob.content == data
    assert blob.headers['cache-control'] == 'no-store'
    assert api.get(f'{path}/blobs/not-a-digest', headers=headers).status_code == 404
    assert api.get(f'/api/v1/worker/base-releases/blobs/{digest}', headers=headers).status_code == 404
    assert base64.b64decode(api.get('/api/v1/worker/base-releases/manifest', headers=headers).json()['manifest']) == b'worker'


def test_rpa_release_missing_bad_signature_and_size_limit(tmp_path, monkeypatch):
    headers = {'Authorization': 'Bearer synthetic-device'}
    path = '/api/v1/worker/rpa-releases'
    assert make_client(None).get(f'{path}/manifest', headers=headers).status_code == 503
    root = tmp_path / 'rpa-app'
    (root / 'packages').mkdir(parents=True)
    (root / 'manifest.json').write_bytes(b'{}')
    (root / 'manifest.sig').write_bytes(b'short')
    assert make_client(tmp_path).get(f'{path}/manifest', headers=headers).status_code == 404
    monkeypatch.setattr('app.modules.workers.base_update_api.MAX_RPA_ARCHIVE_BYTES', 4)
    data = b'too large'
    digest = hashlib.sha256(data).hexdigest()
    (root / 'packages' / f'{digest}.zip').write_bytes(data)
    assert make_client(tmp_path).get(f'{path}/blobs/{digest}', headers=headers).status_code == 404


def test_rpa_release_requires_matching_device_identity(tmp_path, monkeypatch):
    root = tmp_path / 'rpa-app'
    root.mkdir()
    (root / 'manifest.json').write_bytes(b'{}')
    (root / 'manifest.sig').write_bytes(b's' * 64)
    device_id = uuid4()
    app = FastAPI()
    app.include_router(build_rpa_update_router(tmp_path))
    app.dependency_overrides[get_database_session] = lambda: object()
    app.add_exception_handler(WorkerAuthenticationError, lambda _req, _exc: JSONResponse(status_code=401, content={'detail': 'unauthorized'}))

    class Service:
        def __init__(self, _session):
            pass

        def authenticate(self, supplied_device, supplied_token):
            if supplied_device != device_id or supplied_token != 'synthetic-device':
                raise WorkerAuthenticationError()
            return WorkerPrincipal(device_id=device_id)

    monkeypatch.setattr('app.modules.workers.auth.WorkerService', Service)
    api = TestClient(app)
    path = '/api/v1/worker/rpa-releases/manifest'
    assert api.get(path, headers={'Authorization': 'Bearer synthetic-device'}).status_code == 401
    assert api.get(path, headers={'Authorization': 'Bearer synthetic-device', 'X-Device-ID': str(uuid4())}).status_code == 401
    assert api.get(path, headers={'Authorization': 'Bearer invalid', 'X-Device-ID': str(device_id)}).status_code == 401
    assert api.get(path, headers={'Authorization': 'Bearer synthetic-device', 'X-Device-ID': str(device_id)}).status_code == 200
