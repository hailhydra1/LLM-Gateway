from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "LLM Gateway"
    environment: str = "dev"

    # web pages on these origins may call the API from a browser (comma-separated); blank = none
    cors_origins: str = ""
    # bearer token for /metrics. Blank: open when environment is "dev", otherwise switched off
    metrics_token: str = ""
    # folder holding the embedding model files; blank = download them on first use
    embedding_model_dir: str = ""

    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"

    groq_api_key: str = ""
    gemini_api_key: str = ""
    admin_token: str = ""
    # how long a valid API key stays cached in memory (a revoked key works this long); 0 = off
    key_cache_ttl_s: float = 30.0

    # alias=provider:model,... — blank means built-in defaults (see app/routing/aliases.py)
    model_aliases: str = ""

    # fixed delay of the built-in mock provider (load tests measure gateway overhead against it)
    mock_latency_s: float = 0.0

    # fallback routing
    provider_timeout_s: float = 30.0
    backoff_base_s: float = 0.2
    backoff_max_s: float = 2.0

    # circuit breaker (per provider)
    breaker_failure_threshold: int = 5
    breaker_recovery_timeout_s: float = 30.0
    breaker_half_open_max_calls: int = 1

    # rate limiting (per API key); tokens per day 0 = unlimited
    rate_limit_rpm: int = 60
    rate_limit_tokens_per_day: int = 0

    # semantic cache (temperature-0, non-streaming requests only)
    cache_enabled: bool = True
    cache_similarity_threshold: float = 0.95
    cache_ttl_s: int = 3600

    # public demo (/demo/*): no API key, limited per IP and overall per UTC day
    demo_ip_daily_limit: int = 10
    demo_global_daily_cap: int = 200
    demo_alias: str = "fast"
    demo_max_tokens: int = 1024  # Gemini counts its hidden thinking tokens against this
    demo_outage_ttl_s: int = 300  # a simulated outage switches itself off after this long
    demo_stats_cache_s: float = 15  # how long GET /demo/stats reuses its answer (0 = never)
    # proxies in front of the app (e.g. 1 on Render / HF Spaces); 0 = use the socket's address
    demo_trusted_proxy_hops: int = 0


@lru_cache
def get_settings() -> Settings:
    return Settings()
