from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"  # Gathr/.env, any cwd


class Settings(BaseSettings):
    """All config comes from the environment. Missing required vars fail at startup."""

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")

    env: Literal["development", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = False  # JSON lines for deployment, readable text for development

    # Required, no defaults on purpose.
    database_url: str
    jwt_secret: str = Field(min_length=32)

    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_ttl_seconds: int = Field(default=900, ge=60)

    # Default seat-offer window for a new workshop. The instructor may pick another value when
    # creating it (1 to 24 hours); after that it is fixed.
    offer_window_hours: int = Field(default=12, ge=1, le=24)
    offer_floor_minutes: int = Field(default=120, ge=0)
    idempotency_ttl_hours: int = Field(default=24, ge=1)
    sweep_interval_seconds: int = Field(default=30, ge=1)

    # Email. smtp targets MailHog in development; mailgun needs a domain and an API key.
    mail_backend: Literal["smtp", "mailgun"] = "smtp"
    mail_from: str = "Gathr <no-reply@gathr.example.com>"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    mailgun_domain: str | None = None
    mailgun_api_key: SecretStr | None = None
    mailgun_base_url: str = "https://api.mailgun.net"
    mail_timeout_seconds: float = Field(default=5.0, gt=0)
    mail_send_attempts: int = Field(default=3, ge=1)  # quick tries per delivery
    mail_max_attempts: int = Field(default=5, ge=1)  # deliveries before an email is dead
    mail_backoff_base_seconds: int = Field(default=30, ge=1)
    mail_claim_timeout_seconds: int = Field(default=120, ge=10)
    outbox_poll_seconds: int = Field(default=2, ge=1)
    outbox_batch_size: int = Field(default=20, ge=1, le=200)

    # Per process, per minute. Login and signup are keyed by client IP, enrol by user.
    rate_limit_enabled: bool = True
    rate_limit_login_per_minute: int = Field(default=10, ge=1)
    rate_limit_signup_per_minute: int = Field(default=10, ge=1)
    rate_limit_enrol_per_minute: int = Field(default=30, ge=1)

    cors_origins: str = ""

    # Test only: lets the concurrency check show what breaks without the row lock.
    unsafe_disable_workshop_lock: bool = False

    # Dev only: password for users created by the seed script.
    seed_password: str | None = None

    @field_validator("log_level")
    @classmethod
    def _upper_level(cls, v: str) -> str:
        return v.upper()

    @model_validator(mode="after")
    def _no_unsafe_flags_in_production(self) -> "Settings":
        if self.env == "production" and self.unsafe_disable_workshop_lock:
            raise ValueError("UNSAFE_DISABLE_WORKSHOP_LOCK cannot be set when ENV=production.")
        if self.mail_backend == "mailgun" and not (self.mailgun_domain and self.mailgun_api_key):
            raise ValueError("MAIL_BACKEND=mailgun needs MAILGUN_DOMAIN and MAILGUN_API_KEY.")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
