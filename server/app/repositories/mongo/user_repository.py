from datetime import UTC, datetime

from pymongo import DESCENDING, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from app.db.document import document_to_object
from app.repositories.errors import RepositoryConflictError
from app.utils.ids import new_id


def _now() -> datetime:
    return datetime.now(UTC)


def _with_user_defaults(document):
    """Users created before LR5 have no lockout/rotation fields."""
    if document is None:
        return None
    document.setdefault("failed_login_attempts", 0)
    document.setdefault("locked_at", None)
    document.setdefault("password_changed_at", document.get("created_at"))
    document.setdefault("is_technical", False)
    return document_to_object(document)


class MongoUserRepository:
    def __init__(self, db: Database):
        self.db = db

    def get_by_id(self, user_id: str):
        return _with_user_defaults(self.db.users.find_one({"id": user_id}))

    def get_by_email(self, email: str):
        return _with_user_defaults(self.db.users.find_one({"email": email}))

    def create(self, *, email: str, password_hash: str, is_technical: bool = False):
        now = _now()
        user = {
            "id": new_id(),
            "email": email,
            "password_hash": password_hash,
            "created_at": now,
            "failed_login_attempts": 0,
            "locked_at": None,
            "password_changed_at": now,
            "is_technical": is_technical,
        }
        try:
            self.db.users.insert_one(user)
        except DuplicateKeyError as exc:
            raise RepositoryConflictError("User email already exists") from exc
        return document_to_object(user)

    def register_failed_login(self, user_id: str, *, max_attempts: int, now: datetime) -> tuple[int, bool]:
        doc = self.db.users.find_one_and_update(
            {"id": user_id}, {"$inc": {"failed_login_attempts": 1}}, return_document=ReturnDocument.AFTER
        )
        attempts = int(doc.get("failed_login_attempts", 0))
        locked = doc.get("locked_at") is not None
        if not locked and max_attempts > 0 and attempts >= max_attempts:
            self.db.users.update_one({"id": user_id, "locked_at": None}, {"$set": {"locked_at": now}})
            locked = True
        return attempts, locked

    def reset_failed_logins(self, user_id: str) -> None:
        self.db.users.update_one({"id": user_id}, {"$set": {"failed_login_attempts": 0}})

    def unlock(self, user_id: str) -> None:
        self.db.users.update_one({"id": user_id}, {"$set": {"failed_login_attempts": 0, "locked_at": None}})

    def update_password(self, user_id: str, *, password_hash: str, changed_at: datetime) -> None:
        self.db.users.update_one(
            {"id": user_id}, {"$set": {"password_hash": password_hash, "password_changed_at": changed_at}}
        )

    def set_password_changed_at(self, user_id: str, changed_at: datetime) -> None:
        self.db.users.update_one({"id": user_id}, {"$set": {"password_changed_at": changed_at}})

    def delete_with_data(self, user_id: str) -> None:
        for name in (
            "flashcard_best_results",
            "attachments",
            "task_solutions",
            "tasks",
            "topics",
            "refresh_tokens",
            "auth_challenges",
            "trusted_devices",
        ):
            self.db[name].delete_many({"user_id": user_id})
        self.db.users.delete_one({"id": user_id})


class MongoRefreshTokenRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, *, user_id: str, token_hash: str, expires_at: datetime):
        token = {
            "id": new_id(),
            "user_id": user_id,
            "token_hash": token_hash,
            "expires_at": expires_at,
            "created_at": _now(),
            "revoked_at": None,
        }
        self.db.refresh_tokens.insert_one(token)
        return document_to_object(token)

    def get_by_hash_for_update(self, token_hash: str):
        return document_to_object(self.db.refresh_tokens.find_one({"token_hash": token_hash}))

    def revoke(self, token, revoked_at: datetime) -> None:
        self.db.refresh_tokens.update_one({"id": token.id}, {"$set": {"revoked_at": revoked_at}})

    def revoke_all_for_user(self, user_id: str, revoked_at: datetime) -> int:
        result = self.db.refresh_tokens.update_many(
            {"user_id": user_id, "revoked_at": None}, {"$set": {"revoked_at": revoked_at}}
        )
        return int(result.modified_count)

    def rollback(self) -> None:
        return None


class MongoAuthChallengeRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(
        self, *, challenge_id: str, user_id: str, purpose: str, code_hash: str, expires_at: datetime, now: datetime
    ):
        self.db.auth_challenges.update_many(
            {"user_id": user_id, "purpose": purpose, "consumed_at": None}, {"$set": {"consumed_at": now}}
        )
        challenge = {
            "id": challenge_id,
            "user_id": user_id,
            "purpose": purpose,
            "code_hash": code_hash,
            "attempts": 0,
            "expires_at": expires_at,
            "created_at": now,
            "consumed_at": None,
        }
        self.db.auth_challenges.insert_one(challenge)
        return document_to_object(challenge)

    def get_for_update(self, challenge_id: str):
        return document_to_object(self.db.auth_challenges.find_one({"id": challenge_id}))

    def latest_active_for_update(self, user_id: str, purpose: str):
        return document_to_object(
            self.db.auth_challenges.find_one(
                {"user_id": user_id, "purpose": purpose, "consumed_at": None}, sort=[("created_at", DESCENDING)]
            )
        )

    def register_failed_attempt(self, challenge, *, max_attempts: int, now: datetime) -> int:
        doc = self.db.auth_challenges.find_one_and_update(
            {"id": challenge.id}, {"$inc": {"attempts": 1}}, return_document=ReturnDocument.AFTER
        )
        attempts = int(doc["attempts"])
        if attempts >= max_attempts:
            self.consume(challenge, now)
        challenge.attempts = attempts
        return attempts

    def consume(self, challenge, now: datetime) -> None:
        self.db.auth_challenges.update_one({"id": challenge.id}, {"$set": {"consumed_at": now}})
        challenge.consumed_at = now

    def release(self) -> None:
        return None


class MongoTrustedDeviceRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, *, user_id: str, token_hash: str, expires_at: datetime, now: datetime):
        device = {
            "id": new_id(),
            "user_id": user_id,
            "token_hash": token_hash,
            "failed_attempts": 0,
            "created_at": now,
            "last_used_at": now,
            "expires_at": expires_at,
            "revoked_at": None,
        }
        self.db.trusted_devices.insert_one(device)
        return document_to_object(device)

    def get_active(self, *, token_hash: str, user_id: str, now: datetime):
        return document_to_object(
            self.db.trusted_devices.find_one(
                {"token_hash": token_hash, "user_id": user_id, "revoked_at": None, "expires_at": {"$gt": now}}
            )
        )

    def register_failed_attempt(self, device_id: str, *, max_attempts: int, now: datetime) -> tuple[int, bool]:
        doc = self.db.trusted_devices.find_one_and_update(
            {"id": device_id}, {"$inc": {"failed_attempts": 1}}, return_document=ReturnDocument.AFTER
        )
        attempts = int(doc["failed_attempts"])
        revoked = doc.get("revoked_at") is not None
        if not revoked and attempts >= max_attempts:
            self.db.trusted_devices.update_one({"id": device_id, "revoked_at": None}, {"$set": {"revoked_at": now}})
            revoked = True
        return attempts, revoked

    def mark_used(self, device_id: str, *, expires_at: datetime, now: datetime) -> None:
        self.db.trusted_devices.update_one(
            {"id": device_id}, {"$set": {"failed_attempts": 0, "last_used_at": now, "expires_at": expires_at}}
        )

    def revoke_all_for_user(self, user_id: str, revoked_at: datetime) -> int:
        result = self.db.trusted_devices.update_many(
            {"user_id": user_id, "revoked_at": None}, {"$set": {"revoked_at": revoked_at}}
        )
        return int(result.modified_count)

    def count_active_for_user(self, user_id: str, now: datetime) -> int:
        return int(
            self.db.trusted_devices.count_documents(
                {"user_id": user_id, "revoked_at": None, "expires_at": {"$gt": now}}
            )
        )
