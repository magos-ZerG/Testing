"""Per-scenario state shared by hooks and steps."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from support.secrets_provider import generate_password


@dataclass
class TechnicalUser:
    email: str
    password: str
    id: str | None = None
    old_password: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    session_refresh_token: str | None = None  # session opened before the scenario action
    session_access_token: str | None = None


@dataclass
class Redactor:
    """Masks secret values in every assertion message / report attachment."""

    values: set[str] = field(default_factory=set)

    def add(self, *values: str | None) -> None:
        self.values.update(v for v in values if v)

    # Token-like fields are masked even when their values were never seen before
    # (e.g. tokens in an unexpected response that made an assertion fail).
    SENSITIVE_FIELDS = re.compile(
        r'("(?:accessToken|refreshToken|passwordChangeToken|challengeId|code|password|'
        r'newPassword|currentPassword)"\s*:\s*")[^"]*(")'
    )
    JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")
    DEVICE_COOKIE = re.compile(r"(studymate_device=)[^;\s]+")

    def __call__(self, text: str) -> str:
        for value in sorted(self.values, key=len, reverse=True):
            text = text.replace(value, "***")
        text = self.SENSITIVE_FIELDS.sub(r"\1***\2", text)
        text = self.DEVICE_COOKIE.sub(r"\1***", text)
        return self.JWT.sub("***", text)


def new_technical_user(context) -> TechnicalUser:
    tech = TechnicalUser(
        email=f"tech-e2e-{context.run_id}-{uuid.uuid4().hex[:10]}@example.com",
        password=generate_password(),
    )
    context.redact.add(tech.password)
    return tech
