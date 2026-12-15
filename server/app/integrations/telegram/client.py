"""Telegram Bot API client — the subset of the official contract used by StudyMate.

Contract (https://core.telegram.org/bots/api, also lab8/contract/telegram-bot-api.yaml):
  request:  POST {base_url}/bot{token}/{method}, JSON body
  response: {"ok": true, "result": ...}
            {"ok": false, "error_code": int, "description": str, "parameters": {"retry_after": int}}
Methods: getMe, sendMessage, getUpdates.

The token is part of the URL, so the URL is never logged and never put into exceptions.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

MAX_TEXT_LENGTH = 4096  # sendMessage: 1-4096 characters after entities parsing


# ----------------------------------------------------------------------------- contract types
class TgModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class TgUser(TgModel):
    id: int
    is_bot: bool
    first_name: str
    username: str | None = None


class TgChat(TgModel):
    id: int
    type: str
    username: str | None = None
    first_name: str | None = None


class TgMessage(TgModel):
    message_id: int
    date: int
    chat: TgChat
    from_user: TgUser | None = Field(default=None, alias="from")
    text: str | None = None


class TgUpdate(TgModel):
    update_id: int
    message: TgMessage | None = None


# ----------------------------------------------------------------------------- errors
class TelegramError(Exception):
    """Base error of the integration (never contains the bot token)."""

    attempts: int = 1  # how many requests were made before giving up


@dataclass
class TelegramApiError(TelegramError):
    """Telegram answered ok=false."""

    error_code: int
    description: str
    retry_after: int | None = None

    def __str__(self) -> str:
        return f"Telegram API error {self.error_code}: {self.description}"

    @property
    def retryable(self) -> bool:
        return self.error_code == 429 or self.error_code >= 500

    @property
    def chat_unreachable(self) -> bool:
        """The user blocked the bot / deleted the chat: further messages are pointless."""
        return self.error_code == 403 or (self.error_code == 400 and "chat not found" in self.description.lower())


class TelegramTransportError(TelegramError):
    """Network failure / timeout / non-JSON answer."""


# ----------------------------------------------------------------------------- client
@dataclass
class CallResult:
    result: Any
    attempts: int


class TelegramClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        max_retries: int = 3,
        retry_after_cap: float = 30.0,
        http: httpx.Client | None = None,
        sleep=time.sleep,
    ):
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not configured")
        self._prefix = f"{base_url.rstrip('/')}/bot{token}/"
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_after_cap = retry_after_cap
        self._http = http or httpx.Client()
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    # -- public methods ---------------------------------------------------------------
    def get_me(self) -> TgUser:
        return TgUser.model_validate(self.call("getMe").result)

    def send_message(self, chat_id: int, text: str) -> tuple[TgMessage, int]:
        """Returns the sent message and the number of attempts it took."""
        if not 1 <= len(text) <= MAX_TEXT_LENGTH:
            raise ValueError(f"text must be 1..{MAX_TEXT_LENGTH} characters")
        res = self.call("sendMessage", {"chat_id": chat_id, "text": text, "disable_web_page_preview": True})
        return TgMessage.model_validate(res.result), res.attempts

    def get_updates(self, offset: int, timeout: int, limit: int = 100) -> list[TgUpdate]:
        """Long polling: waits up to `timeout` seconds for new updates."""
        params = {"offset": offset, "timeout": timeout, "limit": limit, "allowed_updates": ["message"]}
        res = self.call("getUpdates", params, read_timeout=timeout + self._timeout, retries=0)
        return [TgUpdate.model_validate(u) for u in res.result]

    # -- transport ----------------------------------------------------------------------
    def call(
        self, method: str, params: dict | None = None, *, read_timeout: float | None = None, retries: int | None = None
    ) -> CallResult:
        retries = self._max_retries if retries is None else retries
        attempt = 0
        while True:
            attempt += 1
            try:
                return CallResult(self._call_once(method, params or {}, read_timeout), attempt)
            except (TelegramApiError, TelegramTransportError) as exc:
                if attempt > retries or not _retryable(exc):
                    exc.attempts = attempt
                    raise
                delay = self._backoff(exc, attempt)
                logger.warning("Telegram %s failed (%s), retry %s/%s in %.1fs", method, exc, attempt, retries, delay)
                self._sleep(delay)

    def _backoff(self, exc: TelegramError, attempt: int) -> float:
        if isinstance(exc, TelegramApiError) and exc.retry_after is not None:
            return min(float(exc.retry_after), self._retry_after_cap)  # flood control: wait as told
        return min(0.5 * 2 ** (attempt - 1), self._retry_after_cap)

    def _call_once(self, method: str, params: dict, read_timeout: float | None) -> Any:
        timeout = httpx.Timeout(self._timeout, read=read_timeout or self._timeout)
        try:
            response = self._http.post(self._prefix + method, json=params, timeout=timeout)
            payload = response.json()
        except httpx.HTTPError as exc:
            # str(exc) may contain the URL (with the token): only the exception type is kept.
            raise TelegramTransportError(f"{method}: {type(exc).__name__}") from None
        except ValueError:
            raise TelegramTransportError(f"{method}: non-JSON response, HTTP {response.status_code}") from None
        if not isinstance(payload, dict) or "ok" not in payload:
            raise TelegramTransportError(f"{method}: unexpected response shape")
        if payload["ok"]:
            return payload.get("result")
        raise TelegramApiError(
            error_code=int(payload.get("error_code", response.status_code)),
            description=str(payload.get("description", "")),
            retry_after=(payload.get("parameters") or {}).get("retry_after"),
        )


def _retryable(exc: TelegramError) -> bool:
    return isinstance(exc, TelegramTransportError) or (isinstance(exc, TelegramApiError) and exc.retryable)
