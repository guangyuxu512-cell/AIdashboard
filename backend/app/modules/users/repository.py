from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.users.models import User


class UserRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self, *, offset: int, limit: int) -> list[User]:
        statement = select(User).order_by(User.created_at.desc()).offset(offset).limit(limit)
        return list(self.session.scalars(statement))

    def count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(User)) or 0

    def get(self, user_id: UUID) -> User | None:
        return self.session.get(User, user_id)

    def get_by_login_name(self, login_name: str) -> User | None:
        statement = select(User).where(User.login_name == login_name)
        return self.session.scalar(statement)

    def add(self, user: User) -> None:
        self.session.add(user)

    def ensure_audit_actor(self, user_id: UUID, name: str) -> User | None:
        """Reserve one non-login identity in the caller's transaction, even on concurrent first use."""
        actor = self.get(user_id)
        if actor is not None:
            return actor
        # The first user must remain the human bootstrap administrator.
        if self.session.scalar(select(User.user_id).limit(1)) is None:
            return None
        self.session.execute(
            insert(User).values(user_id=user_id, display_name=name, enabled=False, is_super_account=False)
            .on_conflict_do_nothing(index_elements=[User.user_id])
        )
        return self.get(user_id)
