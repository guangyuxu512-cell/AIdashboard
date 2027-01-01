"""Explicit ownership only. No token values, service credentials or name matching."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.shared.identifiers import generate_id


class ManualRevision(Base):
    __tablename__ = "ai_manual_revisions"
    __table_args__ = (CheckConstraint("version > 0", name="positive_version"),)

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(128))
    audience: Mapped[str] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(Text)
    editor_id: Mapped[UUID | None] = mapped_column(Uuid(), ForeignKey("users.user_id", ondelete="RESTRICT"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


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


class AiAccessKey(Base):
    """One business identity. The legacy token and browser stores remain untouched."""

    __tablename__ = "ai_access_keys"

    token_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=generate_id)
    request_id: Mapped[UUID] = mapped_column(Uuid(), unique=True)
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.user_id", ondelete="RESTRICT"))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("ai_access_keys.token_id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    grants: Mapped[dict] = mapped_column(JSON)
    delegate: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[UUID] = mapped_column(Uuid(), default=generate_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
