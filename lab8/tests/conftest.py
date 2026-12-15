"""LR8 E2E fixtures: the same tests run against the mock server and the real Telegram (LAB8_TELEGRAM_MODE)."""

from __future__ import annotations

import os
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests

MODE = os.environ.get("LAB8_TELEGRAM_MODE", "mock")
API = os.environ.get("LAB8_API_URL", "http://api:8000").rstrip("/")
MOCK = os.environ.get("LAB8_MOCK_URL", "http://telegram-mock:8000").rstrip("/")
TG_BASE = os.environ.get("TELEGRAM_API_BASE_URL", "").rstrip("/")
REMINDER_INTERVAL = float(os.environ.get("TELEGRAM_REMINDER_INTERVAL_SECONDS", "5"))


def secret(name: str) -> str:
    path = Path("/run/secrets") / name
    return path.read_text().strip() if path.exists() else os.environ.get(name.upper(), "")


mock_only = pytest.mark.skipif(
    MODE != "mock",
    reason="needs the mock: fault injection / pressing Start in Telegram cannot be automated with the real service",
)


def wait_until(predicate, timeout: float = 30.0, step: float = 0.5, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    raise AssertionError(f"timeout waiting for {what}")


def ok(response: requests.Response, status: int = 200):
    assert response.status_code == status, (
        f"{response.request.method} {response.url} -> {response.status_code} {response.text[:300]}"
    )
    return response.json() if response.content else None


def new_session() -> requests.Session:
    """No keep-alive: the tests pause for whole reminder cycles, longer than uvicorn's 5 s idle timeout,
    and reusing a connection the server is closing at that moment fails with "RemoteDisconnected"."""
    session = requests.Session()
    session.headers["Connection"] = "close"
    return session


class Student:
    """A technical user (LR5 admin API) logged in to StudyMate."""

    def __init__(self, admin: requests.Session):
        self.admin = admin
        self.email = f"tg-e2e-{uuid.uuid4().hex[:10]}@example.com"
        password = secrets.token_urlsafe(18) + "aA1!"
        self.id = ok(
            admin.post(f"{API}/api/v1/admin/technical-users", json={"email": self.email, "password": password}), 201
        )["id"]
        self.http = new_session()
        tokens = ok(self.http.post(f"{API}/api/v1/auth/login", json={"email": self.email, "password": password}))
        self.http.headers["Authorization"] = f"Bearer {tokens['accessToken']}"

    def push_task(self, title: str, deadline_in: timedelta, status: str = "PLANNED") -> str:
        now = datetime.now(UTC)
        topic, task = f"topic-{uuid.uuid4().hex[:8]}", f"task-{uuid.uuid4().hex[:8]}"
        body = {
            "topics": [
                {"clientId": topic, "title": "Telegram E2E", "operation": "CREATE", "updatedAt": now.isoformat()}
            ],
            "tasks": [
                {
                    "clientId": task,
                    "topicClientId": topic,
                    "title": title,
                    "status": status,
                    "operation": "CREATE",
                    "deadlineAt": (now + deadline_in).isoformat(),
                    "updatedAt": now.isoformat(),
                }
            ],
        }
        result = ok(self.http.post(f"{API}/api/v1/sync/push", json=body))
        return result["tasks"][0]["remoteId"]

    def notifications(self, kind: str | None = None) -> list[dict]:
        rows = ok(self.http.get(f"{API}/api/v1/telegram/notifications"))
        return [n for n in rows if kind is None or n["kind"] == kind]

    def link_status(self) -> dict:
        return ok(self.http.get(f"{API}/api/v1/telegram/link"))


@pytest.fixture(scope="session")
def admin() -> requests.Session:
    session = new_session()
    session.headers["X-Admin-Token"] = secret("admin_api_token")
    assert requests.get(f"{API}/health", timeout=10).json() == {"status": "ok"}
    return session


@pytest.fixture
def student(admin):
    user = Student(admin)
    yield user
    # Technical user is always disposed of (cascade removes its Telegram link and notifications).
    assert admin.delete(f"{API}/api/v1/admin/technical-users/{user.id}").status_code == 204


@pytest.fixture
def mock():
    if MODE != "mock":
        pytest.skip("mock server only")
    return new_session()


def mock_chat_id() -> int:
    return 500_000_000 + secrets.randbelow(400_000_000)


def link_student(student: Student, mock_session) -> int:
    """Mock: the student presses Start (the mock injects "/start <code>"). Real: admin binding to the test chat."""
    if MODE == "mock":
        code = ok(student.http.post(f"{API}/api/v1/telegram/link"))["code"]
        chat_id = mock_chat_id()
        ok(
            mock_session.post(
                f"{MOCK}/__mock/updates", json={"chat_id": chat_id, "text": f"/start {code}", "username": "student"}
            )
        )
    else:
        chat_id = int(os.environ["TELEGRAM_TEST_CHAT_ID"])
        assert (
            student.admin.post(
                f"{API}/api/v1/admin/technical-users/{student.id}/telegram", json={"chatId": chat_id}
            ).status_code
            == 204
        )
    wait_until(lambda: student.link_status().get("active"), what="Telegram link to become active")
    return chat_id
