"""Shared business keys. Every request re-evaluates the owner's current authority."""
import base64
import hmac
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.exc import IntegrityError

from app.modules.access.contracts import HumanPrincipal
from app.modules.api_tokens.exceptions import ApiTokenInvalidError, ApiTokenRecoveryUnavailableError
from app.modules.api_tokens.service import ApiTokenService
from app.modules.audit.models import AuditLog
from app.modules.token_management.models import AiAccessKey as Key
from app.modules.token_management.unified_repository import KeyRepository
from app.modules.users.repository import UserRepository
from app.shared.identifiers import generate_id


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    permissions: list[str] = Field(min_length=1)
    scope: list[str] | None = Field(min_length=1)


class KeyChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    grants: dict[str, Grant] = Field(min_length=1)
    delegate: StrictBool = False
    expiresAt: AwareDatetime | None = None


class Issue(KeyChange):
    requestId: UUID


class Edit(KeyChange):
    revision: UUID


def value_for(key_id, secret):
    if not secret or len(secret.encode()) < 32:
        raise ApiTokenRecoveryUnavailableError()
    data = hmac.digest(secret.encode(), b"siyu-ai-access-v1\0" + key_id.bytes, "sha256")
    return "syai_" + base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def timestamp(value):
    return None if value is None else int((value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp())


def active(record):
    return bool(record and record.enabled and record.revoked_at is None and
                (record.expires_at is None or timestamp(record.expires_at) > datetime.now(UTC).timestamp()))


def effective(grants, parent):
    """Never widen a grant when a parent narrows permissions, scopes or services."""
    if parent is None:
        return grants
    if not active(parent) or not parent.delegate:
        return {}
    result = {}
    for name, child in grants.items():
        ceiling = parent.grants.get(name)
        if not ceiling:
            continue
        permissions = sorted(set(child["permissions"]).intersection(ceiling["permissions"]))
        scope = child["scope"]
        if ceiling["scope"] is not None:
            scope = sorted(set(ceiling["scope"]).intersection(scope if scope is not None else ceiling["scope"]))
        if permissions and scope != []:
            result[name] = {"permissions": permissions, "scope": scope}
    return result


def resolve(db, raw, *, for_write=False):
    if not raw.startswith("syai_") or len(raw) != 48:
        raise ApiTokenInvalidError()
    record = KeyRepository(db).by_hash(ApiTokenService._hash(raw), for_write=for_write)
    if not active(record):
        raise ApiTokenInvalidError()
    owner = UserRepository(db).get(record.owner_user_id)
    if not owner or not owner.enabled or not owner.is_super_account:
        raise ApiTokenInvalidError()
    parent = db.get(Key, record.parent_id) if record.parent_id else None
    if record.parent_id and (not parent or parent.parent_id or parent.owner_user_id != owner.user_id):
        raise ApiTokenInvalidError()
    grants = effective(record.grants, parent)
    if not grants:
        raise ApiTokenInvalidError()
    expires = [timestamp(k.expires_at) for k in (record, parent) if k and k.expires_at]
    return record, grants, min(expires, default=None)


def centre_principal(db, raw):
    key, grants, _ = resolve(db, raw)
    grant = grants.get("centre", {"permissions": [], "scope": None})
    teams = grant["scope"]
    return HumanPrincipal(user_id=key.owner_user_id, display_name=key.name, api_token_id=key.token_id,
                          api_permissions=tuple(grant["permissions"]),
                          api_team_ids=None if teams is None else tuple(UUID(team) for team in teams))


def view(record):
    return {"id": record.token_id.hex, "parentId": record.parent_id.hex if record.parent_id else None,
            "revision": record.revision.hex, "name": record.name, "grants": record.grants,
            "delegate": record.delegate, "enabled": record.enabled, "expiresAt": timestamp(record.expires_at),
            "createdAt": timestamp(record.created_at)}


class AccessService:
    def __init__(self, db, actor, request_id, parent=None):
        self.db, self.actor, self.request_id, self.parent = db, actor, request_id, parent
        self.repo = KeyRepository(db)

    def audit(self, action, row):
        self.db.add(AuditLog(request_id=self.request_id[:128], actor_user_id=self.actor,
                             action="access_key." + action, target_type="access_key", target_id=row.token_id,
                             details={"issuer": self.parent.token_id.hex if self.parent else "administrator",
                                      "revision": row.revision.hex}))

    @property
    def parent_id(self):
        return self.parent.token_id if self.parent else None

    def records(self):
        records = self.repo.records(self.actor, self.parent_id)
        index = {row.token_id: row for row in records}
        if self.parent:
            index[self.parent.token_id] = self.parent
        result = []
        for row in records:
            parent = index.get(row.parent_id)
            rights = effective(row.grants, parent) if not row.parent_id or parent else {}
            result.append({**view(row), "usable": active(row) and bool(rights),
                           "limited": rights != row.grants})
        return result

    def target(self, key_id, revision):
        row = self.repo.lock(self.actor, self.parent_id, key_id)
        if not row:
            raise HTTPException(404, "找不到这份授权")
        if row.revision != revision:
            raise HTTPException(409, "授权已变化，请刷新")
        return row

    def check(self, cmd, grants, parent=None):
        if cmd.expiresAt and cmd.expiresAt <= datetime.now(UTC):
            raise HTTPException(422, "有效期已过")
        if parent and (cmd.delegate or effective(grants, parent) != grants):
            raise HTTPException(403, "只能分配自己已有的权限和范围")
        if parent and parent.expires_at and cmd.expiresAt and timestamp(cmd.expiresAt) > timestamp(parent.expires_at):
            raise HTTPException(403, "有效期超过上级")

    def issue(self, cmd, grants, secret):
        self.check(cmd, grants, self.parent)
        key_id = generate_id()
        raw = value_for(key_id, secret)
        parent_id = self.parent.token_id if self.parent else None
        row = Key(token_id=key_id, owner_user_id=self.actor, token_hash=ApiTokenService._hash(raw),
                  parent_id=parent_id, request_id=cmd.requestId, name=cmd.name, grants=grants,
                  expires_at=cmd.expiresAt, delegate=cmd.delegate, revision=generate_id())
        self.db.add(row)
        self.audit("create", row)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            existing = self.repo.find_request(cmd.requestId)
            if (not existing or existing.owner_user_id != self.actor or existing.parent_id != parent_id or existing.name != cmd.name
                    or existing.delegate != cmd.delegate or existing.grants != grants
                    or timestamp(existing.expires_at) != timestamp(cmd.expiresAt) or not active(existing)):
                raise HTTPException(409, "发放编号已使用，请核对原授权") from None
            return self.reveal(existing.token_id, existing.revision, secret)
        self.db.refresh(row)
        return {"record": view(row), "value": raw}

    def update(self, key_id, cmd, grants):
        row = self.target(key_id, cmd.revision)
        parent = self.parent or (self.db.get(Key, row.parent_id) if row.parent_id else None)
        if row.parent_id and not parent:
            raise HTTPException(409, "上级已失效")
        self.check(cmd, grants, parent)
        row.name, row.grants, row.delegate, row.expires_at = cmd.name, grants, cmd.delegate, cmd.expiresAt
        return self.save(row, "update")

    def save(self, row, action):
        row.revision = generate_id()
        self.audit(action, row)
        self.db.commit()
        self.db.refresh(row)
        return view(row)

    def change(self, key_id, revision, action):
        row = self.target(key_id, revision)
        if action == "revoke":
            row.revoked_at = datetime.now(UTC)
        row.enabled = action == "resume"
        return self.save(row, action)

    def reveal(self, key_id, revision, secret):
        row = self.target(key_id, revision)
        raw = value_for(row.token_id, secret)
        if not active(row) or not hmac.compare_digest(row.token_hash, ApiTokenService._hash(raw)):
            raise HTTPException(409, "无法取回此钥匙")
        resolve(self.db, raw)
        self.audit("reveal", row)
        self.db.commit()
        return {"record": view(row), "value": raw}
