"""Second-factor channel under test: e-mail captured by Mailpit (SMTP sink with REST API)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import requests

CODE_RE = re.compile(r"\b(\d{6})\b")


@dataclass
class Mail:
    id: str
    subject: str
    to: list[str]
    text: str

    def code(self) -> str:
        match = CODE_RE.search(self.text)
        assert match, f"No 6-digit code in e-mail {self.subject!r}"
        return match.group(1)


class Mailbox:
    def __init__(self, base_url: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.http = requests.Session()

    def ping(self) -> None:
        self.http.get(f"{self.base_url}/api/v1/messages", params={"limit": 1}, timeout=10).raise_for_status()

    def _summaries(self, to: str) -> list[dict]:
        response = self.http.get(
            f"{self.base_url}/api/v1/search", params={"query": f'to:"{to}"', "limit": 200}, timeout=10
        )
        response.raise_for_status()
        return response.json().get("messages") or []

    def ids(self, to: str, subject: str | None = None) -> set[str]:
        return {m["ID"] for m in self._summaries(to) if subject is None or m.get("Subject") == subject}

    def _load(self, message_id: str) -> Mail:
        response = self.http.get(f"{self.base_url}/api/v1/message/{message_id}", timeout=10)
        response.raise_for_status()
        data = response.json()
        return Mail(
            id=data["ID"],
            subject=data.get("Subject", ""),
            to=[item.get("Address", "") for item in data.get("To") or []],
            text=data.get("Text", ""),
        )

    def wait_new(self, to: str, subject: str, known: set[str]) -> Mail:
        """Waits for a message with the exact subject that was not present in `known`."""
        deadline = time.monotonic() + self.timeout
        while True:
            fresh = [m for m in self._summaries(to) if m.get("Subject") == subject and m["ID"] not in known]
            if fresh:
                newest = max(fresh, key=lambda m: m.get("Created", ""))
                return self._load(newest["ID"])
            if time.monotonic() > deadline:
                raise AssertionError(f"No new e-mail {subject!r} for {to} within {self.timeout}s")
            time.sleep(0.3)

    def assert_nothing_new(self, to: str, known: set[str], subject: str | None = None, wait: float = 2.0) -> None:
        time.sleep(wait)
        fresh = self.ids(to, subject) - known
        assert not fresh, f"Unexpected e-mail(s) for {to}: {sorted(fresh)}"

    def delete_for(self, to: str) -> None:
        ids = sorted(self.ids(to))
        if ids:
            self.http.delete(f"{self.base_url}/api/v1/messages", json={"IDs": ids}, timeout=10).raise_for_status()
