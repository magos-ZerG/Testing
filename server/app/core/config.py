import os
import secrets
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _secrets_dir() -> str | None:
    """Docker/Compose/Kubernetes secrets: /run/secrets/<field_name> (e.g. jwt_secret).

    Secrets mounted as files never appear in `docker inspect` or process environment.
    """
    path = os.environ.get("SECRETS_DIR", "/run/secrets")
    return path if Path(path).is_dir() else None


class Settings(BaseSettings):
    database_backend: str = "postgresql"
    database_url: str = "postgresql+psycopg://studymate:studymate@localhost:5432/studymate"
    mongo_url: str = "mongodb://studymate:studymate@localhost:27017/studymate?authSource=admin"
    mongo_database: str = "studymate"
    jwt_secret: str = secrets.token_urlsafe(48)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30
    file_storage_dir: str = "./storage/files"
    max_upload_size_bytes: int = 50 * 1024 * 1024

    log_file_path: str = "./logs/studymate-server.log"
    log_level: str = "INFO"
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 5
    run_migrations_on_startup: bool = True

    # --- LR6: logging profile, tracing, telemetry self-metrics ----------------------
    # default  — LOG_LEVEL (INFO), one line per request start/finish and business events;
    # extended — DEBUG + request/response headers and sizes + every SQL statement with timing.
    log_profile: str = "default"
    tracing_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://jaeger:4318"
    otel_service_name: str = "studymate-api"
    otel_environment: str = "lab"
    otel_sample_ratio: float = 1.0
    otel_bsp_max_queue_size: int = 4096
    metrics_enabled: bool = True

    # --- LR8: Telegram Bot API integration ------------------------------------------
    # The external dependency is chosen by configuration only:
    #   real service: TELEGRAM_API_BASE_URL=https://api.telegram.org
    #   mock server:  TELEGRAM_API_BASE_URL=http://telegram-mock:8000
    # TELEGRAM_BOT_TOKEN is a secret: env variable or /run/secrets/telegram_bot_token.
    telegram_enabled: bool = False
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_bot_token: str = ""
    telegram_request_timeout_seconds: float = 10.0
    telegram_poll_timeout_seconds: int = 25
    telegram_max_retries: int = 3
    telegram_retry_after_cap_seconds: int = 30
    telegram_link_code_ttl_seconds: int = 600
    telegram_reminder_window_minutes: int = 24 * 60
    telegram_reminder_interval_seconds: int = 60

    # --- LR5: authentication policy -------------------------------------------------
    # Secure by default. Legacy stands (LR2 E2E, LR4 load test, mobile client) opt out
    # explicitly through environment variables.
    auth_two_factor_enabled: bool = True
    auth_max_failed_login_attempts: int = 5  # 0 disables lockout
    auth_otp_ttl_seconds: int = 300
    auth_otp_max_attempts: int = 3
    auth_recovery_ttl_seconds: int = 900
    auth_password_max_age_days: int = 90  # 0 disables planned password rotation
    auth_password_change_ttl_seconds: int = 600
    # Trusted devices (OWASP "device cookies"): failed attempts are counted per trusted device and,
    # separately, for all unknown devices together, so a lockout caused by a stranger who only knows
    # the e-mail does not block devices the owner has already signed in from. 0 disables device trust.
    auth_device_trust_days: int = 30
    auth_device_cookie_secure: bool = True

    # Service API for technical (test) users. Empty value disables the admin API.
    admin_api_token: str = ""

    # Outgoing mail (second factor, lock notifications, recovery codes).
    smtp_host: str = ""
    smtp_port: int = 25
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = False
    smtp_timeout_seconds: float = 10.0
    mail_from: str = "StudyMate <no-reply@studymate.local>"

    model_config = SettingsConfigDict(
        secrets_dir=_secrets_dir(),
        env_file=".env",
        env_prefix="",
        case_sensitive=False,
    )

    @field_validator("database_backend")
    @classmethod
    def validate_database_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"postgresql", "mongo", "mongodb"}:
            raise ValueError("DATABASE_BACKEND must be one of: postgresql, mongo, mongodb")
        return "mongodb" if normalized == "mongo" else normalized

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("DATABASE_URL must not be empty")
        if not normalized.startswith(("postgresql+psycopg://", "postgresql://")):
            raise ValueError(
                "DATABASE_URL must point to PostgreSQL and start with postgresql+psycopg:// or postgresql://"
            )
        return normalized

    @field_validator("mongo_url")
    @classmethod
    def validate_mongo_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("MONGO_URL must not be empty")
        if not normalized.startswith(("mongodb://", "mongodb+srv://")):
            raise ValueError("MONGO_URL must start with mongodb:// or mongodb+srv://")
        return normalized

    @field_validator("mongo_database")
    @classmethod
    def validate_mongo_database(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("MONGO_DATABASE must not be empty")
        return normalized

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        insecure_values = {"", "change_me", "secret", "default", "jwt_secret"}
        if value.strip().lower() in insecure_values:
            raise ValueError("JWT_SECRET must be set to a strong unique secret")
        if len(value) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters long")
        return value

    @field_validator("log_profile")
    @classmethod
    def validate_log_profile(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"default", "extended"}:
            raise ValueError("LOG_PROFILE must be 'default' or 'extended'")
        return normalized

    @field_validator("otel_sample_ratio")
    @classmethod
    def validate_sample_ratio(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("OTEL_SAMPLE_RATIO must be within [0, 1]")
        return value

    @field_validator("telegram_api_base_url")
    @classmethod
    def validate_telegram_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("TELEGRAM_API_BASE_URL must be an http(s) URL")
        return value

    @field_validator("admin_api_token")
    @classmethod
    def validate_admin_api_token(cls, value: str) -> str:
        value = value.strip()
        if value and len(value) < 32:
            raise ValueError("ADMIN_API_TOKEN must be empty (admin API disabled) or at least 32 characters long")
        return value

    @field_validator(
        "auth_max_failed_login_attempts",
        "auth_password_max_age_days",
        "auth_device_trust_days",
    )
    @classmethod
    def validate_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("value must be >= 0")
        return value

    @field_validator(
        "auth_otp_ttl_seconds",
        "auth_otp_max_attempts",
        "auth_recovery_ttl_seconds",
        "auth_password_change_ttl_seconds",
    )
    @classmethod
    def validate_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("value must be > 0")
        return value


settings = Settings()
Path(settings.file_storage_dir).mkdir(parents=True, exist_ok=True)
Path(settings.log_file_path).parent.mkdir(parents=True, exist_ok=True)
