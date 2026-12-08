from datetime import datetime

from sqlalchemy import case, delete, false, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.study import Attachment, FlashcardBestResult, Task, TaskSolution, Topic
from app.models.user import AuthChallenge, RefreshToken, TrustedDevice, User
from app.repositories.errors import RepositoryConflictError
from app.utils.ids import new_id


class SqlUserRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, user_id: str) -> User | None:
        return self.db.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        return self.db.execute(select(User).where(User.email == email)).scalar_one_or_none()

    def create(self, *, email: str, password_hash: str, is_technical: bool = False) -> User:
        user = User(id=new_id(), email=email, password_hash=password_hash, is_technical=is_technical)
        self.db.add(user)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise RepositoryConflictError("User email already exists") from exc
        self.db.refresh(user)
        return user

    def register_failed_login(self, user_id: str, *, max_attempts: int, now: datetime) -> tuple[int, bool]:
        """Atomically increments the counter and locks the account when the limit is reached.

        Returns (attempts, locked). A single UPDATE ... RETURNING keeps it correct under
        parallel brute-force requests.
        """
        new_value = User.failed_login_attempts + 1
        lock_now = (new_value >= max_attempts) if max_attempts > 0 else false()
        row = self.db.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                failed_login_attempts=new_value,
                locked_at=case((User.locked_at.is_not(None), User.locked_at), (lock_now, now), else_=None),
            )
            .returning(User.failed_login_attempts, User.locked_at)
        ).one()
        self.db.commit()
        self.db.expire_all()
        return int(row[0]), row[1] is not None

    def reset_failed_logins(self, user_id: str) -> None:
        self.db.execute(update(User).where(User.id == user_id).values(failed_login_attempts=0))
        self.db.commit()
        self.db.expire_all()

    def unlock(self, user_id: str) -> None:
        self.db.execute(update(User).where(User.id == user_id).values(failed_login_attempts=0, locked_at=None))
        self.db.commit()
        self.db.expire_all()

    def update_password(self, user_id: str, *, password_hash: str, changed_at: datetime) -> None:
        self.db.execute(
            update(User).where(User.id == user_id).values(password_hash=password_hash, password_changed_at=changed_at)
        )
        self.db.commit()
        self.db.expire_all()

    def set_password_changed_at(self, user_id: str, changed_at: datetime) -> None:
        self.db.execute(update(User).where(User.id == user_id).values(password_changed_at=changed_at))
        self.db.commit()
        self.db.expire_all()

    def delete_with_data(self, user_id: str) -> None:
        """Removes the user and everything owned by them (FK order: children first)."""
        for model in (
            FlashcardBestResult,
            Attachment,
            TaskSolution,
            Task,
            Topic,
            RefreshToken,
            AuthChallenge,
            TrustedDevice,
        ):
            self.db.execute(delete(model).where(model.user_id == user_id))
        self.db.execute(delete(User).where(User.id == user_id))
        self.db.commit()
        self.db.expire_all()


class SqlRefreshTokenRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, *, user_id: str, token_hash: str, expires_at: datetime) -> RefreshToken:
        token = RefreshToken(id=new_id(), user_id=user_id, token_hash=token_hash, expires_at=expires_at)
        self.db.add(token)
        self.db.commit()
        return token

    def get_by_hash_for_update(self, token_hash: str) -> RefreshToken | None:
        return self.db.execute(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
        ).scalar_one_or_none()

    def revoke(self, token: RefreshToken, revoked_at: datetime) -> None:
        token.revoked_at = revoked_at
        self.db.commit()

    def revoke_all_for_user(self, user_id: str, revoked_at: datetime) -> int:
        result = self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
        )
        self.db.commit()
        return int(result.rowcount or 0)

    def rollback(self) -> None:
        self.db.rollback()


class SqlAuthChallengeRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(
        self, *, challenge_id: str, user_id: str, purpose: str, code_hash: str, expires_at: datetime, now: datetime
    ) -> AuthChallenge:
        # Only the newest challenge of a purpose stays valid: a new code invalidates the old one.
        self.db.execute(
            update(AuthChallenge)
            .where(
                AuthChallenge.user_id == user_id,
                AuthChallenge.purpose == purpose,
                AuthChallenge.consumed_at.is_(None),
            )
            .values(consumed_at=now)
        )
        challenge = AuthChallenge(
            id=challenge_id, user_id=user_id, purpose=purpose, code_hash=code_hash, expires_at=expires_at
        )
        self.db.add(challenge)
        self.db.commit()
        return challenge

    def get_for_update(self, challenge_id: str) -> AuthChallenge | None:
        return self.db.execute(
            select(AuthChallenge).where(AuthChallenge.id == challenge_id).with_for_update()
        ).scalar_one_or_none()

    def latest_active_for_update(self, user_id: str, purpose: str) -> AuthChallenge | None:
        return self.db.execute(
            select(AuthChallenge)
            .where(
                AuthChallenge.user_id == user_id,
                AuthChallenge.purpose == purpose,
                AuthChallenge.consumed_at.is_(None),
            )
            .order_by(AuthChallenge.created_at.desc())
            .limit(1)
            .with_for_update()
        ).scalar_one_or_none()

    def register_failed_attempt(self, challenge: AuthChallenge, *, max_attempts: int, now: datetime) -> int:
        challenge.attempts += 1
        if challenge.attempts >= max_attempts:
            challenge.consumed_at = now
        self.db.commit()
        return challenge.attempts

    def consume(self, challenge: AuthChallenge, now: datetime) -> None:
        challenge.consumed_at = now
        self.db.commit()

    def release(self) -> None:
        """Ends a read transaction that holds a row lock without changing anything."""
        self.db.rollback()


class SqlTrustedDeviceRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, *, user_id: str, token_hash: str, expires_at: datetime, now: datetime) -> TrustedDevice:
        device = TrustedDevice(
            id=new_id(), user_id=user_id, token_hash=token_hash, created_at=now, last_used_at=now, expires_at=expires_at
        )
        self.db.add(device)
        self.db.commit()
        return device

    def get_active(self, *, token_hash: str, user_id: str, now: datetime) -> TrustedDevice | None:
        return self.db.execute(
            select(TrustedDevice).where(
                TrustedDevice.token_hash == token_hash,
                TrustedDevice.user_id == user_id,
                TrustedDevice.revoked_at.is_(None),
                TrustedDevice.expires_at > now,
            )
        ).scalar_one_or_none()

    def register_failed_attempt(self, device_id: str, *, max_attempts: int, now: datetime) -> tuple[int, bool]:
        """Atomic, like the user counter: returns (attempts, revoked). Reaching the limit revokes the trust."""
        new_value = TrustedDevice.failed_attempts + 1
        row = self.db.execute(
            update(TrustedDevice)
            .where(TrustedDevice.id == device_id)
            .values(
                failed_attempts=new_value,
                revoked_at=case(
                    (TrustedDevice.revoked_at.is_not(None), TrustedDevice.revoked_at),
                    (new_value >= max_attempts, now),
                    else_=None,
                ),
            )
            .returning(TrustedDevice.failed_attempts, TrustedDevice.revoked_at)
        ).one()
        self.db.commit()
        self.db.expire_all()
        return int(row[0]), row[1] is not None

    def mark_used(self, device_id: str, *, expires_at: datetime, now: datetime) -> None:
        self.db.execute(
            update(TrustedDevice)
            .where(TrustedDevice.id == device_id)
            .values(failed_attempts=0, last_used_at=now, expires_at=expires_at)
        )
        self.db.commit()

    def revoke_all_for_user(self, user_id: str, revoked_at: datetime) -> int:
        result = self.db.execute(
            update(TrustedDevice)
            .where(TrustedDevice.user_id == user_id, TrustedDevice.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
        )
        self.db.commit()
        return int(result.rowcount or 0)

    def count_active_for_user(self, user_id: str, now: datetime) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(TrustedDevice)
                .where(
                    TrustedDevice.user_id == user_id,
                    TrustedDevice.revoked_at.is_(None),
                    TrustedDevice.expires_at > now,
                )
            )
            or 0
        )
