"""Explicit ownership only. No token values, service credentials or name matching."""
from uuid import UUID

from sqlalchemy import ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.shared.identifiers import generate_id


class AiOwner(Base):
    __tablename__ = "token_ai_owners"

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=generate_id)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    revision: Mapped[UUID] = mapped_column(Uuid(), default=generate_id)


class AiGrant(Base):
    __tablename__ = "token_ai_grants"

    reference: Mapped[str] = mapped_column(String(96), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("token_ai_owners.id", ondelete="CASCADE"), index=True,
    )
