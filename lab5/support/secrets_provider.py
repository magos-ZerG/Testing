"""Where E2E secrets come from. Nothing secret is stored in the repository.

Lookup order for a secret <name> (e.g. "admin_api_token"):
  1. /run/secrets/<name>       - Docker/Compose secret (CI and the local Docker stand);
  2. LAB5_<NAME> env variable  - GitLab CI/CD masked + hidden + protected variable;
  3. OS keyring                - local runs: `python3 lab5/scripts/lab5_secrets.py init`
                                 (service "studymate-lab5", Secret Service / KWallet / macOS Keychain).

The technical user's password is never stored anywhere: it is generated for every scenario
and lives only in the memory of the test process until the user is deleted.
"""

from __future__ import annotations

import os
import secrets
import string
from pathlib import Path

KEYRING_SERVICE = "studymate-lab5"
SECRETS_DIR = Path(os.environ.get("LAB5_SECRETS_DIR", "/run/secrets"))


class MissingSecret(RuntimeError):
    pass


def get_secret(name: str) -> str:
    file = SECRETS_DIR / name
    if file.is_file():
        value = file.read_text(encoding="utf-8").strip()
        if value:
            return value

    value = os.environ.get(f"LAB5_{name.upper()}", "").strip()
    if value:
        return value

    try:
        import keyring  # optional dependency, used only outside containers

        value = (keyring.get_password(KEYRING_SERVICE, name) or "").strip()
        if value:
            return value
    except Exception:  # noqa: BLE001 - no keyring backend is a normal situation in CI
        pass

    raise MissingSecret(
        f"Secret {name!r} not found: provide {SECRETS_DIR}/{name}, LAB5_{name.upper()} "
        f"(GitLab CI masked variable) or keyring entry service={KEYRING_SERVICE!r}"
    )


def generate_password(length: int = 24) -> str:
    """Strong random password satisfying any reasonable policy (upper, lower, digit, symbol)."""
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(length))
    return core + secrets.choice(string.ascii_uppercase) + secrets.choice(string.digits) + "!"
