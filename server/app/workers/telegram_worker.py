"""LR8: Telegram worker — a single process (Telegram allows only one getUpdates consumer per bot).

  python -m app.workers.telegram_worker

Two loops:
  updates   — long polling getUpdates, handles /start <code> and /stop, stores the offset in the DB;
  reminders — every TELEGRAM_REMINDER_INTERVAL_SECONDS sends deadline reminders.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Callable

from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.integrations.telegram.client import TelegramApiError, TelegramError
from app.repositories.sql.telegram_repository import SqlTelegramRepository
from app.services.telegram_service import TelegramService, get_telegram_client

logger = logging.getLogger("app.workers.telegram")
stop = threading.Event()


def with_service(action: Callable[[TelegramService], None]) -> None:
    with SessionLocal() as db:
        action(TelegramService(SqlTelegramRepository(db), get_telegram_client()))


def poll_once(tg: TelegramService) -> None:
    offset = tg.repo.get_offset()
    updates = tg.client.get_updates(offset, settings.telegram_poll_timeout_seconds)
    for upd in updates:
        try:
            tg.handle_update(upd)
        except Exception:  # noqa: BLE001 - one bad update must not stop the bot
            logger.exception("Failed to handle Telegram update %s", upd.update_id)
        tg.repo.set_offset(upd.update_id + 1)  # confirmed: Telegram will not resend it


def updates_loop() -> None:
    delay = 1.0
    while not stop.is_set():
        try:
            with_service(poll_once)
            delay = 1.0
        except TelegramApiError as exc:
            # 409: another getUpdates consumer (or a webhook) is active for this bot.
            logger.error("getUpdates rejected: %s", exc)
            delay = min(delay * 2, 30)
        except TelegramError as exc:
            logger.warning("getUpdates failed: %s", exc)
            delay = min(delay * 2, 30)
        except Exception:  # noqa: BLE001 - DB outage etc.: keep the worker alive
            logger.exception("Updates loop error")
            delay = min(delay * 2, 30)
        else:
            continue
        stop.wait(delay)


def send_reminders(tg: TelegramService) -> None:
    sent = tg.send_due_reminders()
    if sent:
        logger.info("Deadline reminders sent: %s", sent)


def reminders_loop() -> None:
    while not stop.is_set():
        try:
            with_service(send_reminders)
        except Exception:  # noqa: BLE001
            logger.exception("Reminders loop error")
        stop.wait(settings.telegram_reminder_interval_seconds)


def main() -> int:
    configure_logging()
    if not settings.telegram_enabled:
        logger.error("TELEGRAM_ENABLED=false: nothing to do")
        return 2
    me = get_telegram_client().get_me()
    logger.info("Telegram worker started | bot=@%s | api=%s", me.username, settings.telegram_api_base_url)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    threads = [threading.Thread(target=fn, name=fn.__name__, daemon=True) for fn in (updates_loop, reminders_loop)]
    for t in threads:
        t.start()
    stop.wait()
    logger.info("Telegram worker stopping")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
