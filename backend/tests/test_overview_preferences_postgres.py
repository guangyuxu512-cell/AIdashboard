"""Concurrent compare-and-save against CI's migrated, disposable PostgreSQL."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, make_url
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.overview_preferences.schemas import SaveOverviewPreferences
from app.modules.overview_preferences.service import OverviewPreferenceConflict, OverviewPreferenceService
from app.modules.users.models import User
from tests.test_overview_preferences import values


def test_postgres_concurrent_preference_updates_are_fenced():
    url = get_settings().database_url
    if os.environ.get("CI") != "true" or url is None or make_url(str(url)).database != "control_center_ci":
        pytest.skip("requires the disposable, migrated CI PostgreSQL database")
    engine = create_engine(str(url))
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

    assert sorted(map(str, race(0))) == ["1", "conflict"]
    assert sorted(map(str, race(1))) == ["2", "conflict"]
    with Session(engine) as session:
        result = OverviewPreferenceService(session).read(user_id)
        assert result.version == 2
        assert result.preferences.operations.pinned in (["a"], ["b"])
    engine.dispose()
