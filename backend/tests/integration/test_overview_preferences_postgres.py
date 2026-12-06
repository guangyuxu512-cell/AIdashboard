"""Concurrent compare-and-save against an explicitly isolated PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.modules.overview_preferences.models import OverviewPreference
from app.modules.overview_preferences.schemas import SaveOverviewPreferences
from app.modules.overview_preferences.service import OverviewPreferenceConflict, OverviewPreferenceService
from app.modules.users.models import User
from tests.test_overview_preferences import values


pytestmark = pytest.mark.integration


def test_postgres_concurrent_preference_updates_are_fenced(postgresql_engine):
    engine = postgresql_engine
    user_id = uuid4()
    with Session(engine) as session:
        session.add(User(user_id=user_id, display_name="Synthetic overview test", enabled=True))
        session.commit()

    def race(version):
        barrier = Barrier(2)

        def attempt(pin):
            data = values()
            data["operations"]["pinned"] = [pin]
            command = SaveOverviewPreferences.model_validate({"expectedVersion": version, "preferences": data})
            with Session(engine) as session:
                barrier.wait(timeout=10)
                try:
                    return OverviewPreferenceService(session).save(user_id, command).version
                except OverviewPreferenceConflict:
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(attempt, ("a", "b")))

    try:
        assert sorted(map(str, race(0))) == ["1", "conflict"]
        assert sorted(map(str, race(1))) == ["2", "conflict"]
        with Session(engine) as session:
            result = OverviewPreferenceService(session).read(user_id)
            assert result.version == 2
            assert result.preferences.operations.pinned in (["a"], ["b"])
    finally:
        with Session(engine) as session:
            session.execute(delete(OverviewPreference).where(OverviewPreference.user_id == user_id))
            session.execute(delete(User).where(User.user_id == user_id))
            session.commit()
