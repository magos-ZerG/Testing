"""Service operations on technical users (E2E test accounts).

Only users created through this API (is_technical=True) can be inspected, aged or deleted,
so a leaked admin token cannot be used to delete or tamper with real student accounts.
"""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status

from app.core.security import hash_password
from app.repositories.errors import RepositoryConflictError
from app.repositories.protocols import TrustedDeviceRepository, UserRepository
from app.services.auth_service import normalize_email

logger = logging.getLogger(__name__)


def technical_user_view(user, trusted_devices: int = 0) -> dict:
    return {
        "id": str(user.id),
        "email": str(user.email),
        "isTechnical": bool(user.is_technical),
        "locked": user.locked_at is not None,
        "failedLoginAttempts": int(user.failed_login_attempts or 0),
        "passwordChangedAt": user.password_changed_at,
        "createdAt": user.created_at,
        "trustedDevices": trusted_devices,
    }


class AdminService:
    def __init__(self, users: UserRepository, devices: TrustedDeviceRepository | None = None):
        self.users = users
        self.devices = devices

    def view(self, user) -> dict:
        count = self.devices.count_active_for_user(user.id, datetime.now(timezone.utc)) if self.devices else 0
        return technical_user_view(user, count)

    def create_technical_user(self, email: str, password: str):
        try:
            user = self.users.create(
                email=normalize_email(email), password_hash=hash_password(password), is_technical=True
            )
        except RepositoryConflictError:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
        logger.info("Technical user created | user_id=%s", user.id)
        return user

    def get_technical_user(self, user_id: str):
        user = self.users.get_by_id(user_id)
        if user is None or not user.is_technical:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Technical user not found")
        return user

    def set_password_age(self, user_id: str, days: int):
        user = self.get_technical_user(user_id)
        changed_at = datetime.now(timezone.utc) - timedelta(days=days)
        self.users.set_password_changed_at(user.id, changed_at)
        logger.info("Technical user password age set | user_id=%s | days=%s", user.id, days)
        return self.get_technical_user(user_id)

    def delete_technical_user(self, user_id: str) -> None:
        user = self.get_technical_user(user_id)
        self.users.delete_with_data(user.id)
        logger.info("Technical user deleted | user_id=%s", user_id)
