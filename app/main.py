import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin, chat, demo, health, usage
from app.api import metrics as metrics_api
from app.auth.store import CachingKeyStore, KeyStore, SqlKeyStore
from app.cache.embedder import OnnxEmbedder
from app.cache.semantic import SemanticCache
from app.config import Settings, get_settings
from app.db.session import make_session_factory
from app.demo.store import DemoStore
from app.errors import install_error_handlers
from app.metrics import Metrics
from app.providers.base import Provider
from app.providers.registry import build_providers
from app.ratelimit.limiter import RateLimiter, RedisRateLimiter, build_redis
from app.requestlog.middleware import RequestLogMiddleware
from app.requestlog.store import RequestLogStore, SqlRequestLogStore
from app.requestlog.writer import AsyncRequestLogger
from app.routing.aliases import Target, parse_aliases
from app.routing.circuit_breaker import InMemoryCircuitBreaker
from app.routing.fallback import FallbackRouter

log = logging.getLogger(__name__)


async def warm_up(cache: SemanticCache) -> None:
    """Load the embedding model now instead of during the first visitor's request."""
    try:
        await cache.embedder.embed("warm up")
    except Exception:
        log.exception("embedder warm-up failed; the first cache lookup will retry")


def build_key_store(settings: Settings) -> KeyStore:
    store = SqlKeyStore(make_session_factory(settings.database_url))
    return CachingKeyStore(store, settings.key_cache_ttl_s) if settings.key_cache_ttl_s else store


def build_request_log_store(settings: Settings) -> RequestLogStore:
    return SqlRequestLogStore(make_session_factory(settings.database_url))


def build_rate_limiter(settings: Settings) -> RateLimiter:
    return RedisRateLimiter(
        build_redis(settings.redis_url), settings.rate_limit_rpm, settings.rate_limit_tokens_per_day
    )


def build_semantic_cache(settings: Settings) -> SemanticCache | None:
    if not settings.cache_enabled:
        return None
    return SemanticCache(
        build_redis(settings.redis_url),
        OnnxEmbedder(settings.embedding_model_dir),
        settings.cache_similarity_threshold,
        settings.cache_ttl_s,
    )


def build_demo_store(settings: Settings) -> DemoStore:
    return DemoStore(
        build_redis(settings.redis_url),
        settings.demo_ip_daily_limit,
        settings.demo_global_daily_cap,
        settings.demo_outage_ttl_s,
    )


def create_app(
    settings: Settings | None = None,
    providers: dict[str, Provider] | None = None,
    aliases: dict[str, list[Target]] | None = None,
    key_store: KeyStore | None = None,
    rate_limiter: RateLimiter | None = None,
    request_log_store: RequestLogStore | None = None,
    cache: SemanticCache | None = None,
    demo_store: DemoStore | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    cache = cache or build_semantic_cache(settings)
    demo_store = demo_store or build_demo_store(settings)
    key_store = key_store or build_key_store(settings)
    rate_limiter = rate_limiter or build_rate_limiter(settings)
    request_log_store = request_log_store or build_request_log_store(settings)
    request_logger = AsyncRequestLogger(request_log_store)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await key_store.init()
        await request_log_store.init()
        warming = asyncio.create_task(warm_up(cache)) if cache is not None else None
        yield
        if warming is not None:
            warming.cancel()
        await request_logger.close()  # write out whatever is still queued

    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.state.settings = settings
    app.state.key_store = key_store
    app.state.rate_limiter = rate_limiter
    app.state.request_log_store = request_log_store
    app.state.request_logger = request_logger
    app.state.cache = cache
    app.state.demo_store = demo_store
    app.state.demo_stats_cache = {}  # range -> (monotonic time, response), see api/demo.py
    app.state.providers = providers if providers is not None else build_providers(settings)
    app.state.aliases = aliases if aliases is not None else parse_aliases(settings.model_aliases)
    app.state.metrics = metrics = Metrics()
    app.state.router = FallbackRouter(
        app.state.providers,
        on_fallback=metrics.fallback,
        timeout_s=settings.provider_timeout_s,
        backoff_base_s=settings.backoff_base_s,
        backoff_max_s=settings.backoff_max_s,
        breaker=InMemoryCircuitBreaker(
            failure_threshold=settings.breaker_failure_threshold,
            recovery_timeout_s=settings.breaker_recovery_timeout_s,
            half_open_max_calls=settings.breaker_half_open_max_calls,
        ),
    )
    metrics.register_breaker(app.state.router.breaker, app.state.providers)
    install_error_handlers(app)
    app.add_middleware(RequestLogMiddleware, logger=request_logger, metrics=metrics)
    origins = [o.strip().rstrip("/") for o in settings.cors_origins.split(",") if o.strip()]
    if origins:
        # added last, so it wraps everything and error responses carry the CORS headers too
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST"],
            allow_headers=["authorization", "content-type"],
        )
    app.include_router(health.router)
    app.include_router(metrics_api.router)
    app.include_router(chat.router)
    app.include_router(usage.router)
    app.include_router(admin.router)
    app.include_router(demo.router)
    return app


app = create_app()
