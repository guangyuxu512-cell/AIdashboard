from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.modules.overview_preferences.repository import OverviewPreferenceRepository
from app.modules.overview_preferences.schemas import OverviewPreferencesRead, SaveOverviewPreferences


class OverviewPreferenceConflict(AppError):
    code = "OVERVIEW_PREFERENCE_CONFLICT"
    message = "看板配置已在其他位置更改，请重新同步"
    status_code = 409


class OverviewPreferenceService:
    def __init__(self, session: Session):
        self.session = session
        self.repository = OverviewPreferenceRepository(session)

    def read(self, user_id: UUID) -> OverviewPreferencesRead:
        row = self.repository.get(user_id)
        if row is None:
            return OverviewPreferencesRead(version=0, preferences=None)
        return OverviewPreferencesRead(version=row.version, preferences=row.preferences)

    def save(self, user_id: UUID, command: SaveOverviewPreferences) -> OverviewPreferencesRead:
        payload = command.preferences.model_dump(mode="json", by_alias=True)
        if not self.repository.compare_and_save(user_id, command.expected_version, payload):
            self.session.rollback()
            raise OverviewPreferenceConflict()
        self.session.commit()
        return OverviewPreferencesRead(version=command.expected_version + 1, preferences=command.preferences)
