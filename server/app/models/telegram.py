"""LR8: Telegram integration — account links, one-time link codes, notification log, polling state."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.user import utcnow


class TelegramLink(Base):
    """A StudyMate account linked to a Telegram private chat (one chat per user)."""

    __tablename__ = "telegram_links"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    deactivated_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TelegramLinkCode(Base):
    """One-time code from the deep link https://t.me/<bot>?start=<code>."""

    __tablename__ = "telegram_link_codes"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TelegramNotification(Base):
    """Every message the server tried to send, with the result returned by Telegram."""

    __tablename__ = "telegram_notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # linked | reminder | test
    # Prevents duplicates, e.g. one reminder per task deadline: "reminder:<task_id>:<deadline>".
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True, unique=True)
    task_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # sent | failed
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class TelegramPollState(Base):
    """Offset for getUpdates (id of the last processed update + 1). Single row, id = 1."""

    __tablename__ = "telegram_poll_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    next_offset: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
