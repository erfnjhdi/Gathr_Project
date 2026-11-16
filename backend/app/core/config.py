from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All config comes from the environment. Missing required vars fail at startup."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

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

    cors_origins: str = ""

    @field_validator("log_level")
    @classmethod
    def _upper_level(cls, v: str) -> str:
        return v.upper()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
