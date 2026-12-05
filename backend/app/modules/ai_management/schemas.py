from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator


AiRevision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
AiWorkflowId = Annotated[str, StringConstraints(pattern=r"^wf_[a-f0-9]{32}$")]
AiWorkflowState = Literal["pending", "running", "completed", "failed", "interrupted"]


class AiWork(BaseModel):
    state: AiWorkflowState
    updatedAt: int = Field(ge=0)


class AiRole(BaseModel):
    id: str = Field(pattern=r"^ai-[a-f0-9]{32}$")
    window: int = Field(gt=0)
    revision: AiRevision
    name: str
    accountName: str
    description: str
    remark: str
    systems: str
    enabled: bool
    work: AiWork | None = None


class AiDirectory(BaseModel):
    connected: bool = False
    roles: list[AiRole] = Field(default_factory=list)


class AiMessage(BaseModel):
    seq: int
    role: Literal["user", "assistant"]
    text: str
    time: int | None = None


class AiHistory(BaseModel):
    messages: list[AiMessage]
    has_more: bool
    next_before: int | None


class AiSend(BaseModel):
    revision: AiRevision
    message: str = Field(min_length=1, max_length=12000)
    request_id: str = Field(pattern=r"^req_[a-f0-9]{32}$")

    @field_validator("message")
    @classmethod
    def nonempty(cls, value: str) -> str:
        value = value.strip()
        if not value or "\0" in value:
            raise ValueError("Message cannot be empty.")
        return value


class AiSendReceipt(BaseModel):
    id: AiWorkflowId
    status: AiWorkflowState
