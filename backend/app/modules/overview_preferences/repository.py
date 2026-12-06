from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.modules.overview_preferences.models import OverviewPreference


class OverviewPreferenceRepository:
    def __init__(self, session: Session):
        self.session = session

    def get(self, user_id: UUID) -> OverviewPreference | None:
        return self.session.get(OverviewPreference, user_id)

    def compare_and_save(self, user_id: UUID, expected_version: int, preferences: dict) -> bool:
        if expected_version == 0:
            insert = sqlite_insert if self.session.get_bind().dialect.name == "sqlite" else pg_insert
            statement = (
                insert(OverviewPreference)
                .values(user_id=user_id, preferences=preferences, version=1)
                .on_conflict_do_nothing(index_elements=[OverviewPreference.user_id])
                .returning(OverviewPreference.user_id)
            )
        else:
            statement = (
                update(OverviewPreference)
                .where(OverviewPreference.user_id == user_id, OverviewPreference.version == expected_version)
                .values(preferences=preferences, version=expected_version + 1, updated_at=func.now())
                .returning(OverviewPreference.user_id)
            )
        return self.session.execute(statement).scalar_one_or_none() is not None
