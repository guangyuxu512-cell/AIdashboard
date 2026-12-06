from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.database import get_database_session
from app.core.config import Settings, get_settings
from app.modules.access.auth import get_human_principal
from app.modules.access.contracts import HumanPrincipal
from app.modules.access.http_guard import require_same_origin
from app.modules.api_tokens.exceptions import ApiTokenPermissionDeniedError
from app.modules.overview_preferences.schemas import OverviewPreferencesRead, SaveOverviewPreferences
from app.modules.overview_preferences.service import OverviewPreferenceService

router = APIRouter(prefix="/api/v1/users/me/overview-preferences", tags=["overview-preferences"])


def human_only(principal: Annotated[HumanPrincipal, Depends(get_human_principal)]) -> HumanPrincipal:
    if principal.api_token_id is not None:
        raise ApiTokenPermissionDeniedError()
    return principal


@router.get("", response_model=OverviewPreferencesRead, response_model_by_alias=True)
def read_preferences(
    response: Response,
    principal: Annotated[HumanPrincipal, Depends(human_only)],
    session: Annotated[Session, Depends(get_database_session)],
) -> OverviewPreferencesRead:
    response.headers["Cache-Control"] = "no-store"
    return OverviewPreferenceService(session).read(principal.user_id)


@router.put("", response_model=OverviewPreferencesRead, response_model_by_alias=True)
def save_preferences(
    command: SaveOverviewPreferences,
    request: Request,
    response: Response,
    principal: Annotated[HumanPrincipal, Depends(human_only)],
    session: Annotated[Session, Depends(get_database_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> OverviewPreferencesRead:
    require_same_origin(request, settings)
    response.headers["Cache-Control"] = "no-store"
    return OverviewPreferenceService(session).save(principal.user_id, command)
