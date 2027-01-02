from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.modules.audit.models import AuditLog
from app.modules.users.repository import UserRepository

from .manual_catalog import AI_PATH, TOPICS, ManualEdit, ManualSeed, visible_topics
from .manual_repository import ManualRepository

SERVER_EDITOR_ID = uuid5(NAMESPACE_URL, "urn:siyu:manual-maintenance")
SERVER_EDITOR_NAME = "手册维护（服务器）"


def summary(row, full, admin):
    data = {"id": row.slug, "title": row.title, "version": row.version, "updatedAt": row.updated_at}
    if admin:
        data["audience"] = TOPICS[row.audience][0]
    else:
        data["path"] = f"{AI_PATH}/{row.slug}"
    if full:
        data["body"] = row.body
    return data


class ManualService:
    def __init__(self, db):
        self.db = db
        self.repo = ManualRepository(db)

    def directory(self, grants, delegate, full=False):
        topics = visible_topics(grants, delegate)
        return {"items": [summary(r, full, False) for r in self.repo.latest(topics, full=full)]}

    def read(self, slug, grants, delegate):
        row = self.repo.get(slug, topics=visible_topics(grants, delegate))
        if not row:
            raise HTTPException(404, "手册不存在或不在当前授权内")
        return summary(row, True, False)

    def catalogue(self):
        return {"items": [summary(r, False, True) for r in self.repo.latest(TOPICS)]}

    def inspect(self, slug, version=None):
        row = self.repo.get(slug, version=version)
        if not row:
            raise HTTPException(404, "未找到手册版本")
        return {**summary(row, True, True), "history": [
            {"version": v, "updatedAt": at} for v, at in self.repo.history(slug)
        ]}

    def check_edit(self, slug, cmd: ManualEdit):
        current = self.repo.get(slug)
        if not current:
            raise HTTPException(404, "未找到手册")
        if current.body != cmd.body and current.version != cmd.version:
            raise HTTPException(409, "手册已更新，请先核对最新版")
        return current

    def edit(self, slug, cmd: ManualEdit, actor, request_id):
        current = self.check_edit(slug, cmd)
        if current.body == cmd.body:
            return self.inspect(slug)
        if actor == SERVER_EDITOR_ID:
            editor = UserRepository(self.db).ensure_audit_actor(SERVER_EDITOR_ID, SERVER_EDITOR_NAME)
            if editor is None:
                raise HTTPException(409, "请先初始化管理员")
            if (editor.enabled or editor.is_super_account or editor.login_name is not None
                    or editor.password_hash is not None or editor.display_name != SERVER_EDITOR_NAME):
                raise HTTPException(409, "手册维护身份已变更，请核对")
        version = current.version + 1
        self.repo.append(slug, current.title, current.audience, cmd.body, version=version, editor=actor)
        self.db.add(AuditLog(request_id=request_id[:128], actor_user_id=actor,
                             action="manual.update", target_type="ai_manual",
                             target_id=uuid5(NAMESPACE_URL, AI_PATH + "/" + slug),
                             details={"manual": slug, "version": version}))
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            latest = self.repo.get(slug)
            if latest and latest.body == cmd.body:
                return self.inspect(slug)
            if latest and latest.version != cmd.version:
                raise HTTPException(409, "手册已更新，请先核对最新版") from None
            raise
        return self.inspect(slug)

    def import_once(self, articles: list[ManualSeed]):
        # Never overwrite online edits. A conflicting original requires explicit reconciliation.
        if not articles or len({a.slug for a in articles}) != len(articles):
            raise ValueError("手册为空或编号重复")
        fresh = []
        for article in articles:
            old = self.repo.get(article.slug, version=1)
            if old is None:
                fresh.append(article)
            elif (old.title, old.audience, old.body) != (article.title, article.audience, article.body):
                raise ValueError("首版内容冲突")
        for article in fresh:
            self.repo.append(**article.model_dump())
        self.db.flush()
        for article in articles:
            row = self.repo.get(article.slug, version=1)
            if not row or (row.title, row.audience, row.body) != (article.title, article.audience, article.body):
                raise ValueError("手册回读不一致")
        self.db.commit()
        return len(fresh)
