"""Thin HTTP clients for the StudyMate public API and the technical-user service API."""
from __future__ import annotations

import requests

TIMEOUT = 20


class StudyMateApi:
    def __init__(self, base_url: str, run_id: str):
        self.base_url = base_url.rstrip("/")
        self.http = requests.Session()
        self.http.headers["User-Agent"] = "studymate-lab5-bdd"
        self.run_id = run_id

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def get(self, path: str, token: str | None = None) -> requests.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.http.get(self._url(path), headers=headers, timeout=TIMEOUT)

    def post(self, path: str, body: dict | None = None, token: str | None = None) -> requests.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.http.post(self._url(path), json=body or {}, headers=headers, timeout=TIMEOUT)


class AdminApi:
    PREFIX = "/api/v1/admin/technical-users"

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.http = requests.Session()
        self.http.headers["X-Admin-Token"] = token
        self.http.headers["User-Agent"] = "studymate-lab5-bdd"

    def create(self, email: str, password: str) -> requests.Response:
        return self.http.post(
            f"{self.base_url}{self.PREFIX}", json={"email": email, "password": password}, timeout=TIMEOUT
        )

    def get(self, user_id: str) -> requests.Response:
        return self.http.get(f"{self.base_url}{self.PREFIX}/{user_id}", timeout=TIMEOUT)

    def set_password_age(self, user_id: str, days: int) -> requests.Response:
        return self.http.post(f"{self.base_url}{self.PREFIX}/{user_id}/password-age", json={"days": days}, timeout=TIMEOUT)

    def delete(self, user_id: str) -> requests.Response:
        return self.http.delete(f"{self.base_url}{self.PREFIX}/{user_id}", timeout=TIMEOUT)
