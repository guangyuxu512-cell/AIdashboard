"""A human assigns existing grants explicitly. Membership never conveys access."""
import asyncio
import re
from collections import defaultdict
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.modules.api_tokens.models import ApiToken
from app.modules.audit.models import AuditLog
from app.modules.token_management.models import AiGrant, AiOwner
from app.modules.token_management.service import TokenManagementService
from app.shared.identifiers import generate_id


REF = re.compile(
    r"centre:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|"
    r"(?:product|operations|listing):[0-9a-f]{32}|listing:legacy:[0-9a-f]{32}:[0-9a-f]{32}|"
    r"collector:[0-9a-f]{32}:[0-9]{1,19}"
)


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    ownerId: UUID | None = None
    revision: UUID | None = None
    refs: list[str]

    @model_validator(mode="after")
    def validate_selection(self):
        if (self.ownerId is None) != (self.revision is None) or (not self.refs and not self.ownerId):
            raise ValueError("请指定授权和版本")
        if len(set(self.refs)) != len(self.refs) or not all(REF.fullmatch(ref) for ref in self.refs):
            raise ValueError("授权编号无效")
        return self


class Removal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ownerId: UUID | None = None
    revision: UUID | None = None
    ref: str | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        if self.ref is not None:
            if self.ownerId or self.revision or not REF.fullmatch(self.ref):
                raise ValueError("只可指定一份未归属授权")
        elif not self.ownerId or not self.revision:
            raise ValueError("请刷新 AI 授权")
        return self


def inventory(db: Session) -> list[dict]:
    rows = db.execute(select(AiOwner, AiGrant.reference).join(AiGrant, AiGrant.owner_id == AiOwner.id)
                      .order_by(AiOwner.name, AiGrant.reference))
    owners = {}
    for owner, ref in rows:
        owners.setdefault(owner.id, {"id": owner.id, "name": owner.name,
                                      "revision": owner.revision, "refs": []})["refs"].append(ref)
    return list(owners.values())


def partition(refs):
    groups = defaultdict(list)
    for ref in sorted(refs):
        service, key = ref.split(":", 1)
        groups[service].append(key)
    return groups


class OwnerService:
    def __init__(self, db: Session, bridge: TokenManagementService, actor_id: UUID, request_id: str):
        self.db = db
        self.bridge = bridge
        self.actor_id = actor_id
        self.request_id = request_id[:128]

    def audit(self, action, target_id, **details):
        self.db.add(AuditLog(request_id=self.request_id, actor_user_id=self.actor_id,
                             action=action, target_type="api_token" if action == "api_token.delete" else "ai_owner",
                             target_id=target_id, details=details))

    def select_owner(self, key, revision):
        try:
            owner = self.db.get(AiOwner, key, with_for_update={"nowait": True}, populate_existing=True)
        except OperationalError as error:
            if getattr(error.orig, "sqlstate", None) != "55P03":
                raise
            raise HTTPException(409, "该 AI 正在更新") from None
        if owner is None or revision != owner.revision:
            raise HTTPException(409, "AI 授权已变化")
        refs = set(self.db.scalars(select(AiGrant.reference).where(AiGrant.owner_id == key)))
        return owner, refs

    def reserve(self, name, refs, key=None, revision=None):
        if key:
            owner, before = self.select_owner(key, revision)
        else:
            owner, before = AiOwner(id=generate_id()), set()
            self.db.add(owner)
        owner.name, owner.revision = name, generate_id()
        try:
            self.db.flush()
            for ref in sorted(refs - before):
                self.db.add(AiGrant(reference=ref, owner_id=owner.id))
            self.db.flush()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(409, "名称或授权已被使用") from None
        return owner, before

    async def remote(self, service, keys, stage):
        try:
            result = await self.bridge.delete_grants(service, keys, check_only=stage != "delete")
        except HTTPException as exc:
            return "changed" if exc.status_code in (404, 409) else "unconfirmed"
        if result.get("conflict") == "children" and stage != "assign":
            return "children"
        if stage == "assign" and result.get("absent") != []:
            return "changed"
        return None if result.get("deleted" if stage == "delete" else "checked") == keys else "unconfirmed"

    async def check(self, groups, stage):
        if "centre" in groups:
            ids = [UUID(key) for key in groups["centre"]]
            query = select(ApiToken.token_id).where(ApiToken.token_id.in_(ids))
            if set(self.db.scalars(query)) != set(ids):
                return {"centre": "changed"}
        services = [s for s in groups if s != "centre"]
        statuses = await asyncio.gather(*(self.remote(s, groups[s], stage) for s in services))
        return {s: error for s, error in zip(services, statuses) if error}

    def unlink(self, owner, refs):
        if refs:
            self.db.execute(delete(AiGrant).where(AiGrant.owner_id == owner.id, AiGrant.reference.in_(refs)))

    async def assign(self, command: Assignment):
        refs = set(command.refs)
        # A competing insert may wait for this same grant. Do not block the event loop.
        owner, before = await run_in_threadpool(self.reserve, command.name, refs, command.ownerId, command.revision)
        failed = await self.check(partition(refs - before), "assign")
        if failed:
            self.db.rollback()
            return {"ok": False, "failed": failed}
        self.unlink(owner, before - refs)
        self.audit("ai_owner.update", owner.id, added=sorted(refs - before), removed=sorted(before - refs))
        if not refs:
            self.db.delete(owner)
        self.db.commit()
        return {"ok": True, "id": owner.id, "revision": owner.revision}

    async def remove(self, command: Removal):
        # A single unassigned row also reserves the unique reference for this transaction.
        if command.ref:
            refs = {command.ref}
            owner, _ = await run_in_threadpool(self.reserve, str(generate_id()), refs)
        else:
            owner, refs = self.select_owner(command.ownerId, command.revision)
        groups = partition(refs)
        failed = await self.check(groups, "check")
        if failed:
            self.db.rollback()
            return {"ok": False, "deleted": [], "failed": failed}

        # Upstreams are independent. Persist confirmed removals, retry only unresolved refs.
        failed = await self.check(groups, "delete")
        if "centre" in groups and "centre" not in failed:
            ids = [UUID(key) for key in groups["centre"]]
            deleted = self.db.scalars(delete(ApiToken).where(ApiToken.token_id.in_(ids))
                                      .returning(ApiToken.token_id)).all()
            for key in deleted:
                self.audit("api_token.delete", key)
            if self.db.scalar(select(ApiToken.token_id).where(ApiToken.token_id.in_(ids))):
                raise HTTPException(409, "中控授权未确认")
        done = sorted(ref for ref in refs if ref.split(":", 1)[0] not in failed)
        self.audit("ai_owner.delete", owner.id, deleted=done, failed=failed)
        if failed and not command.ref:
            self.unlink(owner, done)
            owner.revision = generate_id()
        else:
            self.db.delete(owner)
        self.db.commit()
        return {"ok": not failed, "deleted": done, "failed": failed}
