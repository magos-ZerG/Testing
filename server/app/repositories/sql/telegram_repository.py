"""LR8: persistence of the Telegram integration (PostgreSQL backend)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.study import Task, Topic
from app.models.telegram import TelegramLink, TelegramLinkCode, TelegramNotification, TelegramPollState
from app.utils.ids import new_id

CLOSED_TASK_STATUSES = ("DONE", "ARCHIVED")


class SqlTelegramRepository:
    def __init__(self, db: Session):
        self.db = db

    # ---------------------------------------------------------------- link codes
    def create_link_code(self, user_id: str, code: str, expires_at: datetime) -> TelegramLinkCode:
        # Only the newest code of a user stays valid.
        self.db.execute(
            update(TelegramLinkCode)
            .where(TelegramLinkCode.user_id == user_id, TelegramLinkCode.used_at.is_(None))
            .values(used_at=TelegramLinkCode.expires_at)
        )
        row = TelegramLinkCode(code=code, user_id=user_id, expires_at=expires_at)
        self.db.add(row)
        self.db.commit()
        return row

    def consume_link_code(self, code: str, now: datetime) -> str | None:
        row = self.db.execute(select(TelegramLinkCode).where(TelegramLinkCode.code == code).with_for_update()).scalar()
        if row is None or row.used_at is not None or row.expires_at <= now:
            self.db.rollback()
            return None
        row.used_at = now
        self.db.commit()
        return row.user_id

    # ---------------------------------------------------------------- links
    def get_link(self, user_id: str) -> TelegramLink | None:
        return self.db.get(TelegramLink, user_id)

    def upsert_link(self, user_id: str, chat_id: int, username: str | None, now: datetime) -> TelegramLink:
        link = self.db.get(TelegramLink, user_id) or TelegramLink(user_id=user_id)
        link.chat_id, link.username, link.active = chat_id, username, True
        link.linked_at, link.deactivated_reason = now, None
        self.db.add(link)
        self.db.commit()
        return link

    def deactivate_user(self, user_id: str, reason: str) -> bool:
        result = self.db.execute(
            update(TelegramLink)
            .where(TelegramLink.user_id == user_id, TelegramLink.active.is_(True))
            .values(active=False, deactivated_reason=reason)
        )
        self.db.commit()
        return bool(result.rowcount)

    def deactivate_chat(self, chat_id: int, reason: str) -> int:
        result = self.db.execute(
            update(TelegramLink)
            .where(TelegramLink.chat_id == chat_id, TelegramLink.active.is_(True))
            .values(active=False, deactivated_reason=reason)
        )
        self.db.commit()
        return int(result.rowcount or 0)

    # ---------------------------------------------------------------- notifications
    def add_notification(self, **fields) -> TelegramNotification | None:
        """Stores a notification; None if one with the same dedupe_key already exists."""
        row = TelegramNotification(id=new_id(), **fields)
        self.db.add(row)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return None
        return row

    def existing_dedupe_keys(self, keys: list[str]) -> set[str]:
        if not keys:
            return set()
        rows = self.db.execute(
            select(TelegramNotification.dedupe_key).where(TelegramNotification.dedupe_key.in_(keys))
        ).scalars()
        return {k for k in rows if k}

    def list_notifications(self, user_id: str, limit: int) -> list[TelegramNotification]:
        stmt = (
            select(TelegramNotification)
            .where(TelegramNotification.user_id == user_id)
            .order_by(TelegramNotification.created_at.desc())
            .limit(limit)
        )
        return list(self.db.execute(stmt).scalars())

    # ---------------------------------------------------------------- reminders
    def due_tasks(self, now: datetime, until: datetime) -> list[tuple[Task, Topic, TelegramLink]]:
        """Open tasks with a deadline in (now, until] whose owners have an active Telegram link."""
        stmt = (
            select(Task, Topic, TelegramLink)
            .join(Topic, Topic.id == Task.topic_id)
            .join(TelegramLink, TelegramLink.user_id == Task.user_id)
            .where(
                TelegramLink.active.is_(True),
                Task.is_deleted.is_(False),
                Task.status.not_in(CLOSED_TASK_STATUSES),
                Task.deadline_at > now,
                Task.deadline_at <= until,
            )
            .order_by(Task.deadline_at)
        )
        return [(row[0], row[1], row[2]) for row in self.db.execute(stmt).all()]

    # ---------------------------------------------------------------- getUpdates offset
    def get_offset(self) -> int:
        state = self.db.get(TelegramPollState, 1)
        return state.next_offset if state else 0

    def set_offset(self, offset: int) -> None:
        state = self.db.get(TelegramPollState, 1) or TelegramPollState(id=1)
        state.next_offset = offset
        self.db.add(state)
        self.db.commit()
