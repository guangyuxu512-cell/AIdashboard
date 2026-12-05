from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response

from app.core.config import Settings, get_settings
from app.modules.access.http_guard import require_same_origin
from app.modules.ai_management.schemas import AiDirectory, AiHistory, AiRevision, AiSend, AiSendReceipt, AiWorkflowId
from app.modules.ai_management.service import AiManagementService
from app.modules.api_tokens.api import require_human_administrator


router = APIRouter(
    prefix="/api/v1/ai-management", tags=["ai-management"],
    dependencies=[Depends(require_human_administrator)],
)


def get_ai_management_service(settings: Annotated[Settings, Depends(get_settings)]) -> AiManagementService:
    return AiManagementService(settings)


Bridge = Annotated[AiManagementService, Depends(get_ai_management_service)]
Window = Annotated[int, Path(gt=0, le=2_147_483_647)]


@router.get("/roles", response_model=AiDirectory)
async def roles(response: Response, bridge: Bridge) -> AiDirectory:
    response.headers["Cache-Control"] = "no-store"
    if not bridge.configured:
        return AiDirectory()
    return await bridge.request("GET", "roles", AiDirectory, include_connected=True)


@router.get("/roles/{window}/history", response_model=AiHistory)
async def history(
    response: Response, bridge: Bridge, window: Window, revision: AiRevision,
    before_seq: int | None = None,
) -> AiHistory:
    response.headers["Cache-Control"] = "no-store"
    params = {"revision": revision}
    if before_seq is not None:
        params["before_seq"] = str(before_seq)
    return await bridge.request("GET", f"roles/{window}/history", AiHistory, params=params)


@router.post("/roles/{window}/messages", response_model=AiSendReceipt, status_code=202)
async def send(
    request: Request, response: Response, bridge: Bridge, window: Window, body: AiSend,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AiSendReceipt:
    require_same_origin(request, settings)
    response.headers["Cache-Control"] = "no-store"
    return await bridge.request("POST", f"roles/{window}/messages", AiSendReceipt, body=body.model_dump())


@router.get("/roles/{window}/messages/{workflow_id}", response_model=AiSendReceipt)
async def message_status(
    response: Response, bridge: Bridge, window: Window, workflow_id: AiWorkflowId, revision: AiRevision,
) -> AiSendReceipt:
    response.headers["Cache-Control"] = "no-store"
    return await bridge.request(
        "GET", f"roles/{window}/messages/{workflow_id}", AiSendReceipt, params={"revision": revision},
    )
