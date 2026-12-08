from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import jwt
from passlib.context import CryptContext
from .config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return pwd_context.verify(password, password_hash)


def create_access_token(user_id: str) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    payload = {"sub": user_id, "type": "access", "exp": expires}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])


# --- LR5: one-time codes ---------------------------------------------------------------
def generate_otp(digits: int = 6) -> str:
    return f"{secrets.randbelow(10 ** digits):0{digits}d}"


def hash_one_time_secret(challenge_id: str, secret: str) -> str:
    """Keyed hash: a leaked DB row is useless without JWT_SECRET (6-digit codes are brute-forceable otherwise)."""
    message = f"{challenge_id}:{secret}".encode("utf-8")
    return hmac.new(settings.jwt_secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def one_time_secret_matches(challenge_id: str, secret: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_one_time_secret(challenge_id, secret), expected_hash)
