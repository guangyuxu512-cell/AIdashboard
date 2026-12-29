from sqlalchemy import select

from app.modules.token_management.models import AiAccessKey as Key


class KeyRepository:
    def __init__(self, db):
        self.db = db

    def by_hash(self, digest, *, for_write=False):
        query = select(Key).where(Key.token_hash == digest)
        if for_write:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(query)

    def query(self, owner_id, parent_id):
        q = select(Key).where(Key.owner_user_id == owner_id, Key.revoked_at.is_(None))
        if parent_id is not None:
            q = q.where(Key.parent_id == parent_id)
        return q

    def records(self, owner_id, parent_id):
        return self.db.scalars(self.query(owner_id, parent_id).order_by(Key.created_at.desc())).all()

    def find_request(self, request_id):
        return self.db.scalar(select(Key).where(Key.request_id == request_id))

    def lock(self, owner_id, parent_id, key_id):
        query = self.query(owner_id, parent_id).where(Key.token_id == key_id)
        return self.db.scalar(query.with_for_update().execution_options(populate_existing=True))
