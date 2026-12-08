import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, TypeGuard

from fastapi import HTTPException, status

from app.core.config import settings
from app.core.logging import bind_auth_context, bind_extra_context, bind_user_context
from app.core.security import (
    create_access_token,
    create_refresh_token,
    generate_otp,
    hash_one_time_secret,
    hash_password,
    hash_refresh_token,
    one_time_secret_matches,
    verify_password,
)
from app.repositories.errors import RepositoryConflictError
from app.repositories.protocols import (
    AuthChallengeRepository,
    RefreshTokenRepository,
    TrustedDeviceRepository,
    UserRepository,
)
from app.schemas.auth import LoginRequest, RegisterRequest
from app.services.mail_service import Mailer
from app.utils.ids import new_id

logger = logging.getLogger(__name__)

PURPOSE_LOGIN_OTP = "login_otp"
PURPOSE_RECOVERY = "recovery"
PURPOSE_PASSWORD_CHANGE = "password_change"

HTTP_423_LOCKED = 423

# Device cookie: the route sets/reads it; the service only sees the raw value.
DEVICE_COOKIE_NAME = "studymate_device"
DEVICE_COOKIE_PATH = "/api/v1/auth"
# Internal key of a login result: the route moves it into Set-Cookie and drops it from the JSON body.
ISSUED_DEVICE_TOKEN = "_device_token"

# Same bcrypt cost for unknown e-mails: response time does not reveal whether an account exists.
_DUMMY_PASSWORD_HASH = hash_password("studymate-timing-equalizer")

MSG_INVALID_CREDENTIALS = "Invalid credentials"
MSG_ACCOUNT_LOCKED = "Account locked"
MSG_INVALID_CODE = "Invalid verification code"
MSG_CODE_EXPIRED = "Verification code expired"
MSG_INVALID_RECOVERY = "Invalid or expired recovery code"
MSG_SAME_PASSWORD = "New password must differ from the current one"
MSG_INVALID_CHANGE_TOKEN = "Invalid or expired password change token"
MSG_INVALID_CURRENT_PASSWORD = "Invalid current password"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _now() -> datetime:
    return datetime.now(UTC)


def _token_fingerprint(token: str) -> str:
    digest = hash_refresh_token(token)
    return digest[:12]


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _locked() -> HTTPException:
    return HTTPException(status_code=HTTP_423_LOCKED, detail=MSG_ACCOUNT_LOCKED)


def password_expired(user, now: datetime | None = None) -> bool:
    if settings.auth_password_max_age_days <= 0:
        return False
    changed_at = getattr(user, "password_changed_at", None) or user.created_at
    return _as_utc(changed_at) + timedelta(days=settings.auth_password_max_age_days) <= (now or _now())


class AuthService:
    def __init__(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        challenges: AuthChallengeRepository | None = None,
        mailer: Mailer | None = None,
        devices: TrustedDeviceRepository | None = None,
    ):
        self.users = users
        self.refresh_tokens = refresh_tokens
        self.challenges = challenges
        self.mailer = mailer
        self.devices = devices

    # ------------------------------------------------------------------ registration
    def register_user(self, payload: RegisterRequest):
        email = normalize_email(str(payload.email))
        bind_extra_context(email=email)

        try:
            user = self.users.create(email=email, password_hash=hash_password(payload.password))
        except RepositoryConflictError:
            logger.warning("Registration rejected: email already exists | email=%s", email)
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered") from None

        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        logger.info("User registered | user_id=%s | email=%s", user.id, user.email)
        return user

    # ------------------------------------------------------------------ login, step 1
    def login_user(self, payload: LoginRequest, device_token: str | None = None) -> dict:
        email = normalize_email(str(payload.email))
        bind_extra_context(email=email)
        user = self.users.get_by_email(email)
        if user is None:
            verify_password(payload.password, _DUMMY_PASSWORD_HASH)
            logger.warning("Login failed: invalid credentials | email=%s", email)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_INVALID_CREDENTIALS)

        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        device = self._trusted_device(user, device_token)
        # The lock closes sign-in from unknown devices only; trusted devices keep their own counters.
        if device is None and user.locked_at is not None:
            logger.warning("Login rejected: account is locked for unknown devices")
            raise _locked()

        if not verify_password(payload.password, user.password_hash):
            self._register_failure(user, device, reason="invalid password")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_INVALID_CREDENTIALS)

        if not settings.auth_two_factor_enabled:
            return self._complete_authentication(user, legacy_response=True)

        code = generate_otp()
        challenge = self._new_challenge(user.id, PURPOSE_LOGIN_OTP, code, settings.auth_otp_ttl_seconds)
        self._send(
            user.email,
            "Код входа в StudyMate",
            f"Ваш код для входа в StudyMate: {code}\n\n"
            f"Код действует {settings.auth_otp_ttl_seconds // 60} мин. и может быть использован один раз.\n"
            "Если вы не пытались войти, срочно смените пароль.",
        )
        logger.info(
            "Password accepted, second factor required | challenge_id=%s | trusted_device=%s",
            challenge.id,
            device is not None,
        )
        return {
            "status": "otp_required",
            "channel": "email",
            "challengeId": challenge.id,
            "expiresIn": settings.auth_otp_ttl_seconds,
        }

    # ------------------------------------------------------------------ login, step 2
    def verify_login_code(self, challenge_id: str, code: str, device_token: str | None = None) -> dict:
        challenges = self._require_challenges()
        bind_extra_context(challenge_id=challenge_id)
        now = _now()
        challenge = challenges.get_for_update(challenge_id)
        if not self._challenge_active(challenge, PURPOSE_LOGIN_OTP, now):
            challenges.release()
            logger.warning("2FA rejected: unknown, used or expired challenge")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_CODE_EXPIRED)

        user = self._user_of(challenge)
        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        device = self._trusted_device(user, device_token)
        if device is None and user.locked_at is not None:
            challenges.consume(challenge, now)
            logger.warning("2FA rejected: account is locked for unknown devices")
            raise _locked()

        if not one_time_secret_matches(challenge.id, code.strip(), challenge.code_hash):
            attempts = challenges.register_failed_attempt(
                challenge, max_attempts=settings.auth_otp_max_attempts, now=now
            )
            logger.warning("2FA rejected: invalid code | attempt=%s/%s", attempts, settings.auth_otp_max_attempts)
            self._register_failure(user, device, reason="invalid second factor code")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_INVALID_CODE)

        challenges.consume(challenge, now)
        logger.info("Second factor accepted")
        return self._complete_authentication(user, device=device, device_token=device_token)

    # ------------------------------------------------------------------ planned rotation
    def change_expired_password(self, raw_ticket: str, new_password: str) -> dict:
        challenges = self._require_challenges()
        challenge_id, _, secret = raw_ticket.partition(".")
        now = _now()
        challenge = challenges.get_for_update(challenge_id) if secret else None
        if not self._challenge_active(challenge, PURPOSE_PASSWORD_CHANGE, now) or not one_time_secret_matches(
            challenge.id, secret, challenge.code_hash
        ):
            challenges.release()
            logger.warning("Expired password change rejected: invalid ticket")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_INVALID_CHANGE_TOKEN)

        user = self._user_of(challenge)
        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        if verify_password(new_password, user.password_hash):
            challenges.release()
            logger.warning("Expired password change rejected: same password")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=MSG_SAME_PASSWORD)

        challenges.consume(challenge, now)
        self._set_new_password(user, new_password, reason="planned rotation")
        return {"status": "password_changed"}

    def change_password(self, user, current_password: str, new_password: str) -> dict:
        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        if not verify_password(current_password, user.password_hash):
            self._register_failure(user, reason="invalid current password on change")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_INVALID_CURRENT_PASSWORD)
        if verify_password(new_password, user.password_hash):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=MSG_SAME_PASSWORD)
        self._set_new_password(user, new_password, reason="user request")
        return {"status": "password_changed"}

    # ------------------------------------------------------------------ recovery
    def request_recovery(self, raw_email: str) -> dict:
        email = normalize_email(raw_email)
        bind_extra_context(email=email)
        user = self.users.get_by_email(email)
        if user is None:
            # Identical response: the endpoint must not reveal which e-mails are registered.
            logger.warning("Recovery requested for unknown e-mail")
            return {"status": "accepted"}

        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        code = generate_otp()
        self._new_challenge(user.id, PURPOSE_RECOVERY, code, settings.auth_recovery_ttl_seconds)
        self._send(
            user.email,
            "Восстановление доступа к StudyMate",
            f"Код восстановления доступа: {code}\n\n"
            f"Код действует {settings.auth_recovery_ttl_seconds // 60} мин. "
            "После подтверждения потребуется задать новый пароль, блокировка будет снята.\n"
            "Если вы не запрашивали восстановление, проигнорируйте письмо.",
        )
        logger.info("Recovery code issued")
        return {"status": "accepted"}

    def confirm_recovery(self, raw_email: str, code: str, new_password: str) -> dict:
        challenges = self._require_challenges()
        email = normalize_email(raw_email)
        bind_extra_context(email=email)
        now = _now()
        user = self.users.get_by_email(email)
        challenge = challenges.latest_active_for_update(user.id, PURPOSE_RECOVERY) if user else None
        if user is None or not self._challenge_active(challenge, PURPOSE_RECOVERY, now):
            challenges.release()
            logger.warning("Recovery rejected: no active recovery code")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=MSG_INVALID_RECOVERY)

        bind_user_context(user_id=str(user.id), user_email=str(user.email))
        if not one_time_secret_matches(challenge.id, code.strip(), challenge.code_hash):
            attempts = challenges.register_failed_attempt(
                challenge, max_attempts=settings.auth_otp_max_attempts, now=now
            )
            logger.warning("Recovery rejected: invalid code | attempt=%s/%s", attempts, settings.auth_otp_max_attempts)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=MSG_INVALID_RECOVERY)

        if verify_password(new_password, user.password_hash):
            challenges.release()  # the code stays valid: the user may retry with another password
            logger.warning("Recovery rejected: same password")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=MSG_SAME_PASSWORD)

        challenges.consume(challenge, now)
        self.users.update_password(user.id, password_hash=hash_password(new_password), changed_at=now)
        self.users.unlock(user.id)
        revoked = self.refresh_tokens.revoke_all_for_user(user.id, now)
        self._revoke_devices(user.id, now)
        self._send(
            user.email,
            "Доступ к StudyMate восстановлен",
            "Пароль изменён, блокировка учётной записи снята, все прежние сессии завершены, "
            "доверие ко всем устройствам отозвано.\n"
            "Если это сделали не вы, немедленно обратитесь в поддержку.",
        )
        logger.info("Account recovered and unlocked | revoked_sessions=%s", revoked)
        return {"status": "recovered"}

    # ------------------------------------------------------------------ refresh / logout
    def refresh_access_token(self, raw_refresh_token: str):
        bind_extra_context(refresh_token_fp=_token_fingerprint(raw_refresh_token))
        token_hash = hash_refresh_token(raw_refresh_token)
        record = self.refresh_tokens.get_by_hash_for_update(token_hash)
        now = _now()

        if record is None or record.revoked_at is not None or _as_utc(record.expires_at) < now:
            logger.warning("Refresh token rejected")
            rollback = getattr(self.refresh_tokens, "rollback", None)
            if rollback is not None:
                rollback()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

        # A lock does not end existing sessions: it only closes sign-in from unknown devices,
        # otherwise anyone who knows the e-mail could log the owner out at will.
        access_token = create_access_token(record.user_id)
        new_refresh_token = create_refresh_token()
        self.refresh_tokens.revoke(record, now)
        self.refresh_tokens.create(
            user_id=record.user_id,
            token_hash=hash_refresh_token(new_refresh_token),
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )

        bind_user_context(user_id=str(record.user_id))
        bind_auth_context(subject=str(record.user_id), token_type="refresh")
        bind_extra_context(new_refresh_token_fp=_token_fingerprint(new_refresh_token))
        logger.info("Access token refreshed")
        return {"accessToken": access_token, "refreshToken": new_refresh_token, "tokenType": "bearer"}

    def logout_by_refresh_token(self, raw_refresh_token: str):
        bind_extra_context(refresh_token_fp=_token_fingerprint(raw_refresh_token))
        token_hash = hash_refresh_token(raw_refresh_token)
        record = self.refresh_tokens.get_by_hash_for_update(token_hash)
        if record and record.revoked_at is None:
            self.refresh_tokens.revoke(record, _now())
            bind_user_context(user_id=str(record.user_id))
            bind_auth_context(subject=str(record.user_id), token_type="refresh")
            logger.info("User logged out by refresh token")
        else:
            logger.warning("Logout requested with missing or already revoked refresh token")

    # ------------------------------------------------------------------ helpers
    def _require_challenges(self) -> AuthChallengeRepository:
        if self.challenges is None:
            raise RuntimeError("AuthService was created without an AuthChallengeRepository")
        return self.challenges

    def _user_of(self, challenge):
        user = self.users.get_by_id(challenge.user_id)
        if user is None:  # deleted while the code was still valid
            logger.warning("Challenge belongs to a deleted user")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=MSG_CODE_EXPIRED)
        return user

    @staticmethod
    def _challenge_active(challenge: Any | None, purpose: str, now: datetime) -> TypeGuard[Any]:
        return (
            challenge is not None
            and challenge.purpose == purpose
            and challenge.consumed_at is None
            and _as_utc(challenge.expires_at) > now
        )

    def _new_challenge(self, user_id: str, purpose: str, secret: str, ttl_seconds: int):
        now = _now()
        challenge_id = new_id()
        return self._require_challenges().create(
            challenge_id=challenge_id,
            user_id=user_id,
            purpose=purpose,
            code_hash=hash_one_time_secret(challenge_id, secret),
            expires_at=now + timedelta(seconds=ttl_seconds),
            now=now,
        )

    def _trusted_device(self, user, raw_token: str | None):
        """The user's active trusted device for this cookie, or None (no/unknown/foreign/expired cookie)."""
        if not raw_token or self.devices is None or settings.auth_device_trust_days <= 0:
            return None
        device = self.devices.get_active(token_hash=hash_refresh_token(raw_token), user_id=user.id, now=_now())
        if device is None:
            logger.info("Device cookie ignored: unknown, revoked, expired or issued to another user")
        return device

    def _revoke_devices(self, user_id: str, now: datetime) -> None:
        if self.devices is not None:
            revoked = self.devices.revoke_all_for_user(user_id, now)
            logger.info("Trusted devices revoked | count=%s", revoked)

    def _register_failure(self, user, device=None, *, reason: str) -> None:
        """Counts a failed authentication factor; raises 423 when a limit is reached.

        Trusted device -> its own counter; the limit revokes trust in that device only.
        Unknown device -> the shared counter on the user; the limit locks sign-in from unknown devices.
        Existing sessions are never ended by a lock.
        """
        limit = settings.auth_max_failed_login_attempts
        if limit <= 0:
            logger.warning("Authentication failure (lockout disabled) | reason=%s", reason)
            return
        now = _now()
        if device is not None and self.devices is not None:  # a device is only ever found through self.devices
            attempts, revoked = self.devices.register_failed_attempt(device.id, max_attempts=limit, now=now)
            logger.warning(
                "Authentication failure on trusted device | reason=%s | device_id=%s | attempt=%s/%s",
                reason,
                device.id,
                attempts,
                limit,
            )
            if revoked:
                logger.warning("Trusted device revoked after %s failed attempts | device_id=%s", attempts, device.id)
                raise _locked()
            return

        attempts, locked = self.users.register_failed_login(user.id, max_attempts=limit, now=now)
        logger.warning("Authentication failure | reason=%s | attempt=%s/%s", reason, attempts, limit)
        if locked:
            logger.warning("Sign-in from unknown devices locked after %s failed attempts", attempts)
            if attempts == limit:  # notify once, at the moment of locking
                self._send(
                    user.email,
                    "Учётная запись StudyMate заблокирована",
                    f"Зафиксировано {attempts} неудачных попыток входа подряд с неизвестных устройств, "
                    "вход с новых устройств заблокирован.\n"
                    "На устройствах, где вы уже входили в StudyMate, вход и текущие сессии продолжают работать.\n"
                    "Если это были не вы, смените пароль. Чтобы снять блокировку, запросите код восстановления "
                    "(«Забыли пароль?») и задайте новый пароль.",
                )
            raise _locked()

    def _complete_authentication(
        self, user, legacy_response: bool = False, device=None, device_token: str | None = None
    ) -> dict:
        # A success resets the counter of the channel it came through: the trusted device's own one,
        # or the shared one of unknown devices. The lock itself is lifted only by recovery.
        if device is None:
            self.users.reset_failed_logins(user.id)
        if password_expired(user):
            ticket_secret = create_refresh_token()
            challenge = self._new_challenge(
                user.id, PURPOSE_PASSWORD_CHANGE, ticket_secret, settings.auth_password_change_ttl_seconds
            )
            logger.info("Authentication succeeded but the password is expired: planned change required")
            return {
                "status": "password_change_required",
                "passwordChangeToken": f"{challenge.id}.{ticket_secret}",
                "expiresIn": settings.auth_password_change_ttl_seconds,
            }

        access_token = create_access_token(user.id)
        refresh_token = create_refresh_token()
        self.refresh_tokens.create(
            user_id=user.id,
            token_hash=hash_refresh_token(refresh_token),
            expires_at=_now() + timedelta(days=settings.refresh_token_expire_days),
        )
        bind_auth_context(subject=str(user.id), token_type="access")
        bind_extra_context(refresh_token_fp=_token_fingerprint(refresh_token))
        logger.info("User logged in")
        tokens = {"accessToken": access_token, "refreshToken": refresh_token, "tokenType": "bearer"}
        # 2FA disabled: keep the exact pre-LR5 response shape for existing clients.
        if legacy_response:
            return tokens
        result = {"status": "authenticated", **tokens}
        issued = self._trust_device(user, device, device_token)
        if issued:
            result[ISSUED_DEVICE_TOKEN] = issued
        return result

    def _trust_device(self, user, device, device_token: str | None) -> str | None:
        """After a full sign-in: prolongs the presented trusted device or registers a new one."""
        if self.devices is None or settings.auth_device_trust_days <= 0:
            return None
        now = _now()
        expires_at = now + timedelta(days=settings.auth_device_trust_days)
        if device is not None:
            self.devices.mark_used(device.id, expires_at=expires_at, now=now)
            logger.info("Trusted device used | device_id=%s", device.id)
            return device_token
        raw = secrets.token_urlsafe(32)
        created = self.devices.create(
            user_id=user.id, token_hash=hash_refresh_token(raw), expires_at=expires_at, now=now
        )
        logger.info("New trusted device registered | device_id=%s", created.id)
        return raw

    def _set_new_password(self, user, new_password: str, *, reason: str) -> None:
        now = _now()
        self.users.update_password(user.id, password_hash=hash_password(new_password), changed_at=now)
        revoked = self.refresh_tokens.revoke_all_for_user(user.id, now)
        self._revoke_devices(user.id, now)
        self._send(
            user.email,
            "Пароль StudyMate изменён",
            "Пароль вашей учётной записи изменён, все прежние сессии завершены.\n"
            "Если это сделали не вы, восстановите доступ через «Забыли пароль?».",
        )
        logger.info("Password changed | reason=%s | revoked_sessions=%s", reason, revoked)

    def _send(self, to: str, subject: str, body: str) -> None:
        if self.mailer is None:
            logger.warning("No mailer configured, e-mail skipped | subject=%s", subject)
            return
        try:
            self.mailer.send(to=str(to), subject=subject, body=body)
        except Exception:  # noqa: BLE001 - SMTP outage must not leak details to the client
            logger.exception("E-mail delivery failed | subject=%s", subject)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="E-mail delivery failed"
            ) from None
