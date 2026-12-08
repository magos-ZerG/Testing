"""Thin HTTP clients for the StudyMate public API and the technical-user service API."""

from __future__ import annotations

from http.cookiejar import DefaultCookiePolicy

import requests

TIMEOUT = 20
DEVICE_COOKIE = "studymate_device"


class StudyMateApi:
    def __init__(self, base_url: str, run_id: str):
        self.base_url = base_url.rstrip("/")
        self.http = requests.Session()
        self.http.headers["User-Agent"] = "studymate-lab5-bdd"
        # Cookies are never stored automatically: each step states explicitly which device
        # (device cookie) a request comes from, so scenarios cannot leak trust into each other.
        self.http.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        self.run_id = run_id

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    @staticmethod
    def _headers(token: str | None, device: str | None) -> dict:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if device:
            headers["Cookie"] = f"{DEVICE_COOKIE}={device}"
        return headers

    def get(self, path: str, token: str | None = None, device: str | None = None) -> requests.Response:
        return self.http.get(self._url(path), headers=self._headers(token, device), timeout=TIMEOUT)

    def post(
        self, path: str, body: dict | None = None, token: str | None = None, device: str | None = None
    ) -> requests.Response:
        return self.http.post(self._url(path), json=body or {}, headers=self._headers(token, device), timeout=TIMEOUT)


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
        return self.http.post(
            f"{self.base_url}{self.PREFIX}/{user_id}/password-age", json={"days": days}, timeout=TIMEOUT
        )

    def delete(self, user_id: str) -> requests.Response:
        return self.http.delete(f"{self.base_url}{self.PREFIX}/{user_id}", timeout=TIMEOUT)
