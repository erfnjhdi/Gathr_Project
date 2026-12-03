from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"  # Gathr/.env, any cwd


class Settings(BaseSettings):
    """All config comes from the environment. Missing required vars fail at startup."""

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")

    env: Literal["development", "production"] = "development"
    log_level: str = "INFO"

    # Required, no defaults on purpose.
    database_url: str
    jwt_secret: str = Field(min_length=32)

    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_ttl_seconds: int = Field(default=900, ge=60)

    offer_window_hours: int = Field(default=24, ge=1)
    offer_floor_minutes: int = Field(default=120, ge=0)
    idempotency_ttl_hours: int = Field(default=24, ge=1)
    sweep_interval_seconds: int = Field(default=30, ge=1)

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
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
