from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "LLM Gateway"
    environment: str = "dev"

    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"

    groq_api_key: str = ""
    gemini_api_key: str = ""
    admin_token: str = ""

    # alias=provider:model,... — blank means built-in defaults (see app/routing/aliases.py)
    model_aliases: str = ""

    # fallback routing
    provider_timeout_s: float = 30.0
    backoff_base_s: float = 0.2
    backoff_max_s: float = 2.0

    # circuit breaker (per provider)
    breaker_failure_threshold: int = 5
    breaker_recovery_timeout_s: float = 30.0
    breaker_half_open_max_calls: int = 1


@lru_cache
def get_settings() -> Settings:
    return Settings()
