"""LR8: StudyMate <-> Telegram scenario.

1. Linking: the app shows https://t.me/<bot>?start=<code>; the student presses Start in Telegram,
   the bot receives "/start <code>" (getUpdates) and the chat is linked to the account.
2. Deadline reminders: open tasks whose deadline is within TELEGRAM_REMINDER_WINDOW_MINUTES get
   one reminder per deadline (dedupe key), sent with sendMessage.
3. Test message, unlink (/stop in Telegram or DELETE /api/v1/telegram/link).
Every sendMessage result is logged (status, Telegram message_id, attempts, error).
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from fastapi import HTTPException, status

from app.core.config import settings
from app.integrations.telegram.client import (
    TelegramApiError,
    TelegramClient,
    TelegramError,
    TgUpdate,
    TgUser,
)
from app.models.study import Task, Topic
from app.repositories.sql.telegram_repository import SqlTelegramRepository

logger = logging.getLogger(__name__)

MSG_LINKED = "✅ Аккаунт StudyMate привязан. Сюда будут приходить напоминания о дедлайнах. Отключить: /stop"
MSG_BAD_CODE = "⚠️ Ссылка недействительна или устарела. Получите новую в приложении StudyMate (Профиль → Telegram)."
MSG_STOPPED = "🔕 Уведомления StudyMate отключены. Чтобы включить снова, привяжите Telegram в приложении."
MSG_HELP = "Это бот StudyMate. Привязать аккаунт: Профиль → Telegram в приложении. Отключить уведомления: /stop"
MSG_TEST = "🔔 Тестовое уведомление StudyMate: интеграция с Telegram работает."


def _now() -> datetime:
    return datetime.now(UTC)


@lru_cache(maxsize=1)
def get_telegram_client() -> TelegramClient:
    """One HTTP client per process (connection pool); configuration decides mock vs real Telegram."""
    return TelegramClient(
        settings.telegram_api_base_url,
        settings.telegram_bot_token,
        timeout=settings.telegram_request_timeout_seconds,
        max_retries=settings.telegram_max_retries,
        retry_after_cap=settings.telegram_retry_after_cap_seconds,
    )


@lru_cache(maxsize=1)
def bot_identity() -> TgUser:
    return get_telegram_client().get_me()


def task_deadline(task: Task) -> datetime:
    """Deadline in UTC (reminder candidates always have one: see SqlTelegramRepository.due_tasks)."""
    if task.deadline_at is None:
        raise ValueError(f"task {task.id} has no deadline")
    return task.deadline_at if task.deadline_at.tzinfo else task.deadline_at.replace(tzinfo=UTC)


def reminder_text(task: Task, topic: Topic, now: datetime) -> str:
    deadline = task_deadline(task)
    minutes = max(0, int((deadline - now).total_seconds() // 60))
    left = f"{round(minutes / 60)} ч" if minutes >= 60 else f"{minutes} мин"
    return (
        f"⏰ Дедлайн через {left}: «{task.title}»\nТема: {topic.title}\nСрок: {deadline.strftime('%d.%m.%Y %H:%M')} UTC"
    )


class TelegramService:
    def __init__(self, repo: SqlTelegramRepository, client: TelegramClient):
        self.repo = repo
        self.client = client

    # ---------------------------------------------------------------- linking
    def start_link(self, user_id: str) -> dict:
        code = secrets.token_urlsafe(18)  # A-Z a-z 0-9 _ - ; deep-link payload limit is 64
        expires_at = _now() + timedelta(seconds=settings.telegram_link_code_ttl_seconds)
        self.repo.create_link_code(user_id, code, expires_at)
        username = bot_identity().username
        return {
            "code": code,
            "deepLink": f"https://t.me/{username}?start={code}",
            "botUsername": username,
            "expiresAt": expires_at,
        }

    def handle_update(self, upd: TgUpdate) -> None:
        msg = upd.message
        if msg is None or not msg.text or msg.chat.type != "private":
            return
        command, _, payload = msg.text.strip().partition(" ")
        if command == "/start" and payload:
            self._link_by_code(msg.chat.id, msg.chat.username, payload.strip())
        elif command == "/stop":
            self.repo.deactivate_chat(msg.chat.id, "stopped by the user in Telegram")
            self._reply(msg.chat.id, MSG_STOPPED)
        else:
            self._reply(msg.chat.id, MSG_HELP)

    def _link_by_code(self, chat_id: int, username: str | None, code: str) -> None:
        user_id = self.repo.consume_link_code(code, _now())
        if user_id is None:
            logger.warning("Telegram link rejected: unknown or expired code")
            self._reply(chat_id, MSG_BAD_CODE)
            return
        self.repo.upsert_link(user_id, chat_id, username, _now())
        logger.info("Telegram chat linked | user_id=%s", user_id)
        self.deliver(user_id, chat_id, "linked", MSG_LINKED)

    def bind_chat(self, user_id: str, chat_id: int) -> None:
        """Service binding without /start (technical users: real-service E2E and demo)."""
        self.repo.upsert_link(user_id, chat_id, None, _now())

    def unlink(self, user_id: str) -> bool:
        return self.repo.deactivate_user(user_id, "unlinked in StudyMate")

    def link_status(self, user_id: str) -> dict:
        link = self.repo.get_link(user_id)
        if link is None:
            return {"linked": False, "active": False}
        return {
            "linked": True,
            "active": link.active,
            "chatUsername": link.username,
            "linkedAt": link.linked_at,
            "deactivatedReason": link.deactivated_reason,
        }

    # ---------------------------------------------------------------- messages
    def send_test(self, user_id: str):
        link = self.repo.get_link(user_id)
        if link is None or not link.active:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Telegram is not linked")
        return self.deliver(user_id, link.chat_id, "test", MSG_TEST)

    def send_due_reminders(self, now: datetime | None = None) -> int:
        now = now or _now()
        until = now + timedelta(minutes=settings.telegram_reminder_window_minutes)
        candidates = [
            (t, tp, ln, f"reminder:{t.id}:{int(task_deadline(t).timestamp())}")
            for t, tp, ln in self.repo.due_tasks(now, until)
        ]
        done = self.repo.existing_dedupe_keys([key for *_, key in candidates])
        sent = 0
        for task, topic, link, key in candidates:
            if key in done:
                continue
            note = self.deliver(
                task.user_id, link.chat_id, "reminder", reminder_text(task, topic, now), dedupe_key=key, task_id=task.id
            )
            sent += int(bool(note) and note.status == "sent")
        return sent

    def deliver(
        self,
        user_id: str,
        chat_id: int,
        kind: str,
        text: str,
        *,
        dedupe_key: str | None = None,
        task_id: str | None = None,
    ):
        """sendMessage + result log. A blocked bot deactivates the link."""
        fields = {
            "user_id": user_id,
            "chat_id": chat_id,
            "kind": kind,
            "text": text,
            "dedupe_key": dedupe_key,
            "task_id": task_id,
        }
        try:
            message, attempts = self.client.send_message(chat_id, text)
            fields.update(status="sent", attempts=attempts, telegram_message_id=message.message_id)
        except TelegramApiError as exc:
            if exc.chat_unreachable:
                self.repo.deactivate_chat(chat_id, exc.description[:255])
            fields.update(status="failed", attempts=exc.attempts, error=str(exc)[:255])
        except TelegramError as exc:
            fields.update(status="failed", attempts=exc.attempts, error=str(exc)[:255])
        logger.info("Telegram %s %s | user_id=%s", kind, fields["status"], user_id)
        return self.repo.add_notification(**fields)

    def _reply(self, chat_id: int, text: str) -> None:
        try:
            self.client.send_message(chat_id, text)
        except TelegramError as exc:
            logger.warning("Telegram reply failed: %s", exc)


def notification_dto(n) -> dict:
    return {
        "id": n.id,
        "kind": n.kind,
        "status": n.status,
        "attempts": n.attempts,
        "taskId": n.task_id,
        "telegramMessageId": n.telegram_message_id,
        "error": n.error,
        "text": n.text,
        "createdAt": n.created_at,
    }
