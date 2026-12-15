"""LR8: mock server of the Telegram Bot API (subset used by StudyMate).

Implements the official contract (https://core.telegram.org/bots/api, lab8/contract/telegram-bot-api.yaml):
  {base}/bot<token>/getMe | sendMessage | getUpdates   (GET or POST; JSON body, form or query string)
  success: {"ok": true, "result": ...}
  error:   {"ok": false, "error_code": N, "description": "...", "parameters": {"retry_after": S}}
Behaviour that matters for the integration is reproduced:
  * 401 "Unauthorized" for a malformed / wrong token;
  * a bot can message only chats that wrote to it first: 400 "Bad Request: chat not found";
  * 403 "Forbidden: bot was blocked by the user" after /__mock/chats/{id}/block;
  * getUpdates offset confirmation, long polling, 409 "Conflict" for a concurrent consumer.
Control API for tests and demos (not part of Telegram): /__mock/*  and the web page "/".
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel

BOT_TOKEN = os.environ.get("MOCK_BOT_TOKEN", "")  # empty: any well-formed token is accepted
BOT_ID = int(os.environ.get("MOCK_BOT_ID", "7000000001"))
BOT_USERNAME = os.environ.get("MOCK_BOT_USERNAME", "studymate_mock_bot")
LATENCY_MS = float(os.environ.get("MOCK_LATENCY_MS", "0"))  # simulated network/Telegram latency
TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
MAX_TEXT = 4096
CONFLICT = "Conflict: terminated by other getUpdates request; make sure that only one bot instance is running"

REQUESTS = Counter("telegram_mock_requests_total", "Bot API requests", ["method", "code"])
LATENCY = Histogram("telegram_mock_request_seconds", "Bot API request handling time", ["method"])


class ApiError(Exception):
    def __init__(self, code: int, description: str, retry_after: int | None = None):
        self.code, self.description, self.retry_after = code, description, retry_after


@dataclass
class Fault:
    method: str
    error_code: int = 500
    description: str = "Internal Server Error"
    retry_after: int | None = None
    delay_ms: int = 0
    times: int = 1


@dataclass
class State:
    next_update_id: int = 100_000
    updates: list[dict] = field(default_factory=list)
    chats: dict[int, dict] = field(default_factory=dict)
    blocked: set[int] = field(default_factory=set)
    messages: list[dict] = field(default_factory=list)  # everything the bot sent
    message_ids: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    faults: list[Fault] = field(default_factory=list)
    poll_generation: int = 0
    new_update: asyncio.Event = field(default_factory=asyncio.Event)


state = State()
app = FastAPI(title="Telegram Bot API mock (StudyMate LR8)", version="1.0")


def bot_user() -> dict:
    return {
        "id": BOT_ID,
        "is_bot": True,
        "first_name": "StudyMate",
        "username": BOT_USERNAME,
        "can_join_groups": False,
        "can_read_all_group_messages": False,
        "supports_inline_queries": False,
    }


# ----------------------------------------------------------------------------- Bot API methods
def get_me(_params: dict) -> Any:
    return bot_user()


def _chat_id(params: dict) -> int:
    raw = params.get("chat_id")
    if raw in (None, ""):
        raise ApiError(400, "Bad Request: chat_id is empty")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ApiError(400, "Bad Request: chat not found") from None


def send_message(params: dict) -> Any:
    chat_id = _chat_id(params)
    text = str(params.get("text") or "")
    if not text.strip():
        raise ApiError(400, "Bad Request: message text is empty")
    if len(text) > MAX_TEXT:
        raise ApiError(400, "Bad Request: message is too long")
    if chat_id in state.blocked:
        raise ApiError(403, "Forbidden: bot was blocked by the user")
    chat = state.chats.get(chat_id)
    if chat is None:
        raise ApiError(400, "Bad Request: chat not found")
    state.message_ids[chat_id] += 1
    message = {
        "message_id": state.message_ids[chat_id],
        "from": bot_user(),
        "chat": chat,
        "date": int(time.time()),
        "text": text,
    }
    state.messages.append(message)
    return message


def _int_param(params: dict, name: str, default: int, low: int, high: int) -> int:
    return max(low, min(int(params.get(name) or default), high))


def _begin_poll(offset: int) -> int:
    """Confirms updates below offset and makes this request the only active consumer."""
    if offset:
        state.updates = [u for u in state.updates if u["update_id"] >= offset]  # confirmed updates are forgotten
    state.poll_generation += 1
    state.new_update.set()  # wakes up a previous long poll: it must end with 409
    state.new_update = asyncio.Event()
    return state.poll_generation


async def get_updates(params: dict) -> Any:
    offset = int(params.get("offset") or 0)
    limit = _int_param(params, "limit", 100, 1, 100)
    deadline = time.monotonic() + _int_param(params, "timeout", 0, 0, 50)
    generation = _begin_poll(offset)
    while True:
        if generation != state.poll_generation:
            raise ApiError(409, CONFLICT)
        pending = [u for u in state.updates if u["update_id"] >= offset][:limit]
        remaining = deadline - time.monotonic()
        if pending or remaining <= 0:
            return pending
        event = state.new_update
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), remaining)


METHODS = {"getme": get_me, "sendmessage": send_message, "getupdates": get_updates}


def take_fault(method: str) -> Fault | None:
    for fault in state.faults:
        if fault.method.lower() in (method.lower(), "*"):
            fault.times -= 1
            if fault.times <= 0:
                state.faults.remove(fault)
            return fault
    return None


def error_response(exc: ApiError) -> JSONResponse:
    body: dict[str, Any] = {"ok": False, "error_code": exc.code, "description": exc.description}
    if exc.retry_after is not None:
        body["parameters"] = {"retry_after": exc.retry_after}
    return JSONResponse(body, status_code=exc.code)


async def read_params(request: Request) -> dict:
    params: dict[str, Any] = dict(request.query_params)
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        body = await request.json()
        params.update(body if isinstance(body, dict) else {})
    elif "form" in ctype:
        params.update(dict(await request.form()))
    return params


async def run_method(method: str, params: dict) -> Any:
    handler = METHODS.get(method.lower())
    if handler is None:
        raise ApiError(404, "Not Found")
    fault = take_fault(method)
    if fault and fault.delay_ms:
        await asyncio.sleep(fault.delay_ms / 1000)
    if fault and fault.error_code:
        raise ApiError(fault.error_code, fault.description, fault.retry_after)
    result = handler(params)
    return await result if asyncio.iscoroutine(result) else result


@app.api_route("/bot{token}/{method}", methods=["GET", "POST"])
async def bot_api(token: str, method: str, request: Request):
    started = time.perf_counter()
    if LATENCY_MS:
        await asyncio.sleep(LATENCY_MS / 1000)
    try:
        if not TOKEN_RE.match(token) or (BOT_TOKEN and token != BOT_TOKEN):
            raise ApiError(401, "Unauthorized")
        result = await run_method(method, await read_params(request))
        response: Response = JSONResponse({"ok": True, "result": result})
    except ApiError as exc:
        response = error_response(exc)
    name = method if method.lower() in METHODS else "unknown"
    REQUESTS.labels(name, str(response.status_code)).inc()
    LATENCY.labels(name).observe(time.perf_counter() - started)
    return response


# ----------------------------------------------------------------------------- control API (tests, demo)
class IncomingMessage(BaseModel):
    chat_id: int
    text: str
    username: str | None = None
    first_name: str = "Student"


class FaultSpec(BaseModel):
    method: str
    error_code: int = 500
    description: str = "Internal Server Error"
    retry_after: int | None = None
    delay_ms: int = 0
    times: int = 1


@app.post("/__mock/updates")
def user_writes_to_bot(msg: IncomingMessage):
    """Simulates a Telegram user sending a message (e.g. "/start <code>") to the bot."""
    chat = {"id": msg.chat_id, "type": "private", "first_name": msg.first_name, "username": msg.username}
    state.chats[msg.chat_id] = chat
    state.blocked.discard(msg.chat_id)
    user = {"id": msg.chat_id, "is_bot": False, "first_name": msg.first_name, "username": msg.username}
    update = {
        "update_id": state.next_update_id,
        "message": {
            "message_id": state.next_update_id,
            "from": user,
            "chat": chat,
            "date": int(time.time()),
            "text": msg.text,
        },
    }
    state.next_update_id += 1
    state.updates.append(update)
    state.new_update.set()
    return update


@app.get("/__mock/messages")
def sent_messages(chat_id: int | None = None):
    return [m for m in state.messages if chat_id is None or m["chat"]["id"] == chat_id]


@app.post("/__mock/chats/{chat_id}/block")
def block_bot(chat_id: int):
    state.blocked.add(chat_id)
    return {"blocked": chat_id}


@app.post("/__mock/faults")
def add_fault(spec: FaultSpec):
    state.faults.append(Fault(**spec.model_dump()))
    return {"faults": len(state.faults)}


@app.get("/__mock/stats")
def stats():
    return {
        "chats": len(state.chats),
        "blocked": len(state.blocked),
        "pending_updates": len(state.updates),
        "messages_sent": len(state.messages),
        "faults_pending": len(state.faults),
    }


@app.delete("/__mock/reset")
def reset():
    global state
    state.new_update.set()
    state = State()
    return {"reset": True}


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def page():
    """Demo page: what the bot sent to each chat + a form to write to the bot as a user."""
    rows = "".join(
        f"<tr><td>{m['chat']['id']}</td><td>{html.escape(m['chat'].get('username') or '')}</td>"
        f"<td>{time.strftime('%H:%M:%S', time.localtime(m['date']))}</td>"
        f"<td><pre>{html.escape(m['text'])}</pre></td></tr>"
        for m in reversed(state.messages[-100:])
    )
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>Telegram mock</title>
<meta http-equiv="refresh" content="3"><style>body{{font:14px system-ui;margin:24px;max-width:1000px}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:4px 8px;vertical-align:top}}
pre{{margin:0;white-space:pre-wrap}}</style></head><body>
<h1>Telegram Bot API mock — @{html.escape(BOT_USERNAME)}</h1>
<p>Это заглушка Telegram для тестов и демонстрации StudyMate. Сообщения бота ниже; страница обновляется каждые 3 с.</p>
<form onsubmit="fetch('/__mock/updates',{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify({{chat_id:Number(this.chat.value),text:this.text.value,username:this.user.value}})}});
return false">
Написать боту как пользователь: chat_id <input name="chat" value="555000111" size="10">
username <input name="user" value="student" size="10"> текст <input name="text" value="/start " size="40">
<button>Отправить</button></form>
<h2>Отправлено ботом ({len(state.messages)})</h2>
<table><tr><th>chat_id</th><th>username</th><th>время</th><th>текст</th></tr>{rows}</table></body></html>"""
