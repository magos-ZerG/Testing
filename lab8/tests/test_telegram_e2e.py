"""LR8 E2E: StudyMate <-> Telegram Bot API integration (real HTTP: tests -> API/worker -> Telegram or mock).

Common scenarios run in both modes; failure scenarios need fault injection and run only with the mock.
"""

from __future__ import annotations

import time
from datetime import timedelta

import requests
from conftest import API, MOCK, MODE, REMINDER_INTERVAL, link_student, mock_chat_id, mock_only, ok, wait_until


def mock_messages(chat_id: int) -> list[dict]:
    return ok(requests.get(f"{MOCK}/__mock/messages", params={"chat_id": chat_id}, timeout=10))


def add_fault(**spec) -> None:
    ok(requests.post(f"{MOCK}/__mock/faults", json=spec, timeout=10))


# ----------------------------------------------------------------------------- both modes
def test_bot_identity_comes_from_configured_endpoint(student):
    bot = ok(student.http.get(f"{API}/api/v1/telegram/bot"))
    assert bot["username"]
    expected = "http://telegram-mock:8000" if MODE == "mock" else "https://api.telegram.org"
    assert bot["apiBaseUrl"] == expected


def test_deep_link_points_to_the_bot(student):
    bot = ok(student.http.get(f"{API}/api/v1/telegram/bot"))
    link = ok(student.http.post(f"{API}/api/v1/telegram/link"))
    assert link["deepLink"] == f"https://t.me/{bot['username']}?start={link['code']}"
    assert len(link["code"]) <= 64  # Telegram deep-link payload limit


def _reminder_is_sent_once(student, chat_id: int) -> str:
    title = f"LR8 reminder {time.strftime('%H:%M:%S')}"
    task_id = student.push_task(title, timedelta(hours=2))  # deadline in 2 hours -> one reminder
    reminder = wait_until(lambda: student.notifications("reminder"), what="deadline reminder")[0]
    assert reminder["status"] == "sent", reminder
    assert reminder["taskId"] == task_id and reminder["telegramMessageId"]
    assert title in reminder["text"] and "Дедлайн через 2 ч" in reminder["text"]
    if MODE == "mock":
        assert any(title in m["text"] for m in mock_messages(chat_id))
    time.sleep(REMINDER_INTERVAL * 2.5)  # several reminder cycles: still one reminder (dedupe key)
    assert len(student.notifications("reminder")) == 1
    return title


def _test_message_is_delivered(student) -> None:
    note = ok(student.http.post(f"{API}/api/v1/telegram/test-message"))
    assert note["status"] == "sent" and note["telegramMessageId"]


def _unlink_stops_notifications(student, title: str) -> None:
    ok(student.http.delete(f"{API}/api/v1/telegram/link"))
    assert student.link_status()["active"] is False
    student.push_task(f"{title} (after unlink)", timedelta(hours=3))
    time.sleep(REMINDER_INTERVAL * 2.5)
    assert len(student.notifications("reminder")) == 1  # nothing is sent to an unlinked chat


def test_reminder_test_message_and_unlink(student, request):
    mock_session = request.getfixturevalue("mock") if MODE == "mock" else None
    chat_id = link_student(student, mock_session)
    title = _reminder_is_sent_once(student, chat_id)
    _test_message_is_delivered(student)
    _unlink_stops_notifications(student, title)


def test_task_without_upcoming_deadline_gets_no_reminder(student, request):
    mock_session = request.getfixturevalue("mock") if MODE == "mock" else None
    link_student(student, mock_session)
    student.push_task("far away", timedelta(days=10))
    student.push_task("already done", timedelta(hours=1), status="DONE")
    time.sleep(REMINDER_INTERVAL * 2.5)
    assert student.notifications("reminder") == []


# ----------------------------------------------------------------------------- mock only: protocol details
@mock_only
def test_start_links_account_and_bot_confirms(student, mock):
    chat_id = link_student(student, mock)
    status = student.link_status()
    assert status["chatUsername"] == "student"
    linked = wait_until(lambda: student.notifications("linked"), what="'linked' confirmation")[0]
    assert linked["status"] == "sent"
    assert any("Аккаунт StudyMate привязан" in m["text"] for m in mock_messages(chat_id))


@mock_only
def test_invalid_link_code_is_rejected(student, mock):
    chat_id = mock_chat_id()
    ok(mock.post(f"{MOCK}/__mock/updates", json={"chat_id": chat_id, "text": "/start not-a-valid-code"}))
    wait_until(lambda: any("недействительна" in m["text"] for m in mock_messages(chat_id)), what="rejection reply")
    assert student.link_status()["linked"] is False


@mock_only
def test_stop_command_disables_notifications(student, mock):
    chat_id = link_student(student, mock)
    ok(mock.post(f"{MOCK}/__mock/updates", json={"chat_id": chat_id, "text": "/stop"}))
    wait_until(lambda: student.link_status()["active"] is False, what="link deactivated by /stop")
    assert "stopped by the user" in student.link_status()["deactivatedReason"]


@mock_only
def test_flood_control_429_is_retried_after_retry_after(student, mock):
    link_student(student, mock)
    add_fault(method="sendMessage", error_code=429, description="Too Many Requests: retry after 1", retry_after=1)
    started = time.monotonic()
    note = ok(student.http.post(f"{API}/api/v1/telegram/test-message"))
    assert note["status"] == "sent" and note["attempts"] == 2
    assert time.monotonic() - started >= 1.0  # waited retry_after


@mock_only
def test_server_errors_exhaust_retries_and_are_logged(student, mock):
    link_student(student, mock)
    add_fault(method="sendMessage", error_code=502, description="Bad Gateway", times=4)  # 1 try + 3 retries
    note = ok(student.http.post(f"{API}/api/v1/telegram/test-message"))
    assert note["status"] == "failed" and note["attempts"] == 4
    assert "502" in note["error"]
    assert student.link_status()["active"] is True  # a temporary outage does not unlink


@mock_only
def test_blocked_bot_deactivates_link(student, mock):
    chat_id = link_student(student, mock)
    ok(mock.post(f"{MOCK}/__mock/chats/{chat_id}/block"))
    note = ok(student.http.post(f"{API}/api/v1/telegram/test-message"))
    assert note["status"] == "failed" and "403" in note["error"]
    status = student.link_status()
    assert status["active"] is False and "blocked" in status["deactivatedReason"]
