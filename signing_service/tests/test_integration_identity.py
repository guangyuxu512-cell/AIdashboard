"""Optional isolated PostgreSQL check of the existing device identity contract."""
import asyncio
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from signing_service.api import create_app
from signing_service.auth import DeviceAuthorizer


@pytest.mark.skipif(os.environ.get('SIGNER_INTEGRATION_TEST') != '1', reason='requires the dedicated integration database')
def test_signer_uses_real_device_identity_without_persisting_fixtures():
    from app.core.config import Settings
    from app.core.database import get_database_session
    from fastapi import FastAPI
    from app.modules.access.models import Team
    from app.modules.devices.models import Device
    from app.modules.users.models import User  # Register the Device creator foreign key.
    from app.modules.workers.models import WorkerDeviceCredential
    from app.modules.workers.security import generate_worker_token, hash_worker_token
    from app.modules.workers.api import router as worker_router

    engine = None
    failure = None
    try:
        settings = Settings(_env_file=Path(os.environ['SIGNER_INTEGRATION_ENV']))
        url = make_url(str(settings.database_url))
        if url.database != 'control_center_integration' or url.host not in {'127.0.0.1', 'localhost'}:
            raise ValueError('not the integration database')
        url = url.set(port=int(os.environ['SIGNER_INTEGRATION_PORT']))
        engine = create_engine(url, connect_args={'connect_timeout': 5})
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                if connection.scalar(text('SELECT current_database()')) != 'control_center_integration':
                    raise ValueError('unexpected connected database')
                with Session(bind=connection) as session:
                    team_id, device_id = uuid4(), uuid4()
                    token = generate_worker_token()
                    session.add(Team(team_id=team_id, name='isolated signing test', enabled=True))
                    session.flush()
                    session.add(Device(device_id=device_id, team_id=team_id, display_name='fixture', enabled=True))
                    session.flush()
                    session.add(WorkerDeviceCredential(device_id=device_id, token_hash=hash_worker_token(token), enabled=True))
                    session.flush()
                    center = FastAPI()
                    center.include_router(worker_router)
                    center.dependency_overrides[get_database_session] = lambda: session

                    async def exercise():
                        identity = DeviceAuthorizer('http://127.0.0.1',
                            transport=httpx.ASGITransport(app=center), cache_seconds=0)
                        signer = create_app(identity)
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=signer),
                                                     base_url='http://signer') as client:
                            payload = {'query': 'appid=1&n=1', 'user_agent': 'synthetic agent',
                                       'body_base64': '', 'aid': 4272, 'page_id': 6241}
                            headers = {'Authorization': 'Bearer ' + token, 'X-Device-ID': str(device_id)}
                            response = await client.post('/v1/sign', headers=headers, json=payload)
                            assert response.status_code == 200 and response.json()['signature']
                            wrong = await client.post('/v1/sign', headers={**headers, 'X-Device-ID': str(uuid4())},
                                                      json=payload)
                            assert wrong.status_code == 403
                        await identity.close()
                    asyncio.run(exercise())
            finally:
                if transaction.is_active:
                    transaction.rollback()
            if connection.scalar(text('SELECT count(*) FROM teams WHERE team_id = :team_id'),
                                 {'team_id': team_id}) != 0:
                raise RuntimeError('integration fixture was not rolled back')
    except Exception as error:
        # Database driver exceptions can contain credentials in their text.
        failure = type(error).__name__
    finally:
        if engine is not None:
            engine.dispose()
    if failure:
        pytest.fail('integration identity check failed: ' + failure, pytrace=False)
