import asyncio
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.database import Base, get_database_session
from app.main import create_app
from app.modules.human_auth.models import HumanSession
from app.modules.human_auth.passwords import PasswordService
from app.modules.overview_preferences.models import OverviewPreference
from app.modules.users.models import User


def values():
    def area():
        return {"order": [], "hidden": [], "trackHidden": [], "pinned": []}

    return {name: area() for name in ("operations", "library", "afterSales", "listing", "actors")}


def test_preferences_follow_authenticated_user_and_reject_stale_writes():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, HumanSession.__table__, OverviewPreference.__table__])
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    password = "synthetic-password-for-test"
    passwords = PasswordService()
    with factory() as session:
        session.add_all([
            User(user_id=uuid4(), display_name=name, login_name=name, password_hash=passwords.hash_password(password),
                 is_super_account=name == "alice")
            for name in ("alice", "bob")
        ])
        session.commit()

    app = create_app()
    settings = Settings(runtime_environment="test")

    def database():
        with factory() as session:
            yield session

    app.dependency_overrides[get_database_session] = database
    app.dependency_overrides[get_settings] = lambda: settings
    url = "/api/v1/users/me/overview-preferences"

    async def exercise():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as first, \
                AsyncClient(transport=transport, base_url="http://testserver") as second, \
                AsyncClient(transport=transport, base_url="http://testserver") as other:
            assert (await first.get(url)).status_code == 401
            for client, name in ((first, "alice"), (second, "alice"), (other, "bob")):
                assert (await client.post("/api/v1/auth/login", json={"login_name": name, "password": password})).status_code == 200
            assert (await first.get(url)).json() == {"version": 0, "preferences": None}
            data = values()
            data["operations"]["pinned"] = ["group-1"]
            assert (await first.put(url, json={"expectedVersion": 0, "preferences": data},
                                    headers={"Origin": "https://not-testserver.example"})).status_code == 403
            for client in (first, second, other):
                client.headers["Origin"] = "http://testserver"
            saved = await first.put(url, json={"expectedVersion": 0, "preferences": data})
            assert saved.status_code == 200
            assert saved.headers["cache-control"] == "no-store"
            assert (await second.get(url)).json() == {"version": 1, "preferences": data}
            assert (await other.get(url)).json() == {"version": 0, "preferences": None}
            assert (await second.put(url, json={"expectedVersion": 0, "preferences": values()})).status_code == 409
            data["operations"]["pinned"] = ["group-2"]
            assert (await second.put(url, json={"expectedVersion": 1, "preferences": data})).status_code == 200
            assert (await first.put(url, json={"expectedVersion": 1, "preferences": values()})).status_code == 409
            assert (await first.get(url)).json()["preferences"]["operations"]["pinned"] == ["group-2"]
            assert (await other.put(url, json={"expectedVersion": 0, "preferences": values(), "userId": "alice"})).status_code == 422
            assert (await other.put(url, json={"expectedVersion": 0, "preferences": values()})).status_code == 200
            assert (await first.get(url)).json()["preferences"]["operations"]["pinned"] == ["group-2"]

    asyncio.run(exercise())
    engine.dispose()
