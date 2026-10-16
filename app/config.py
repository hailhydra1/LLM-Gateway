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


@lru_cache
def get_settings() -> Settings:
    return Settings()
