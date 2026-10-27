import fakeredis
import pytest

import app.main
from app.auth.store import InMemoryKeyStore
from app.demo.store import DemoStore
from app.ratelimit.limiter import RedisRateLimiter
from app.requestlog.store import InMemoryRequestLogStore


@pytest.fixture(autouse=True)
def _default_key_store(monkeypatch):
    """Apps built without an explicit key_store get an in-memory one that accepts 'test-key',
    so tests never need a database. Auth behaviour itself is covered in test_auth.py."""
    monkeypatch.setattr(
        app.main, "build_key_store", lambda settings: InMemoryKeyStore(("test-key",))
    )


@pytest.fixture(autouse=True)
def _default_rate_limiter(monkeypatch):
    """Apps built without an explicit rate_limiter get one backed by fakeredis (it runs the real
    Lua script), so tests never need a Redis server."""
    monkeypatch.setattr(
        app.main,
        "build_rate_limiter",
        lambda settings: RedisRateLimiter(
            fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()),
            settings.rate_limit_rpm,
            settings.rate_limit_tokens_per_day,
        ),
    )


@pytest.fixture(autouse=True)
def _default_demo_store(monkeypatch):
    """Apps built without an explicit demo_store get one backed by fakeredis."""
    monkeypatch.setattr(
        app.main,
        "build_demo_store",
        lambda settings: DemoStore(
            fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()),
            settings.demo_ip_daily_limit,
            settings.demo_global_daily_cap,
            settings.demo_outage_ttl_s,
        ),
    )


@pytest.fixture(autouse=True)
def _default_no_cache(monkeypatch):
    """No semantic cache unless a test passes one (the real embedder would download a model)."""
    monkeypatch.setattr(app.main, "build_semantic_cache", lambda settings: None)


@pytest.fixture(autouse=True)
def _default_request_log_store(monkeypatch):
    """Request log rows go to memory (`app.state.request_log_store.rows`), not a database."""
    monkeypatch.setattr(
        app.main, "build_request_log_store", lambda settings: InMemoryRequestLogStore()
    )
