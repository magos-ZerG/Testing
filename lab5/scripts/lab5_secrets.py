#!/usr/bin/env python3
"""Local secret storage for LR5 in the OS keyring (python `keyring`).

  python3 lab5/scripts/lab5_secrets.py init     # generate and store missing secrets
  python3 lab5/scripts/lab5_secrets.py status   # which secrets are stored (values are never printed)
  python3 lab5/scripts/lab5_secrets.py clear    # remove them from the keyring
  python3 lab5/scripts/lab5_secrets.py get NAME # used by run-lab5.sh (prints to a pipe only)

Backends: Secret Service (GNOME Keyring / KWallet) on Linux, Keychain on macOS,
Credential Locker on Windows. In GitLab CI the same names are provided as masked
CI/CD variables LAB5_<NAME> instead, see LAB5.md.
"""

import secrets
import sys

SERVICE = "studymate-lab5"
NAMES = ("admin_api_token", "jwt_secret", "db_password")


def _keyring():
    try:
        import keyring
    except ImportError:
        sys.exit("python package 'keyring' is not installed: pip install --user keyring")
    return keyring


def _init(kr) -> int:
    for name in NAMES:
        if kr.get_password(SERVICE, name):
            print(f"{name}: already stored")
        else:
            kr.set_password(SERVICE, name, secrets.token_urlsafe(48))
            print(f"{name}: generated and stored")
    return 0


def _status(kr) -> int:
    print(f"backend: {kr.get_keyring().__class__.__name__}")
    for name in NAMES:
        print(f"{name}: {'stored' if kr.get_password(SERVICE, name) else 'missing'}")
    return 0


def _clear(kr) -> int:
    for name in NAMES:
        try:
            kr.delete_password(SERVICE, name)
            print(f"{name}: removed")
        except Exception:  # noqa: BLE001 - backend-specific "not found" errors
            print(f"{name}: not stored")
    return 0


def _get(kr, name: str) -> int:
    if sys.stdout.isatty():
        sys.exit("refusing to print a secret to a terminal")
    value = kr.get_password(SERVICE, name)
    if not value:
        return 1
    sys.stdout.write(value)
    return 0


COMMANDS = {"init": _init, "status": _status, "clear": _clear}


def main(argv: list[str]) -> int:
    if len(argv) == 1 and argv[0] in COMMANDS:
        return COMMANDS[argv[0]](_keyring())
    if len(argv) == 2 and argv[0] == "get":
        return _get(_keyring(), argv[1])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
