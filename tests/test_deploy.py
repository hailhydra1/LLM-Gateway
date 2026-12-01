"""Settings that only matter once deployed: CORS, /metrics access, hosted connection URLs."""

import httpx
import numpy as np
import pytest

from app.cache.embedder import mean_pool
from app.config import Settings
from app.db.session import make_session_factory, normalise_database_url
from app.main import create_app
from app.ratelimit.limiter import build_redis

SITE = "https://playground.example.app"


def client(**settings) -> httpx.AsyncClient:
    app = create_app(Settings(_env_file=None, **settings))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")


def preflight(origin: str) -> dict[str, str]:
    return {
        "origin": origin,
        "access-control-request-method": "POST",
        "access-control-request-headers": "content-type",
    }


async def test_cors_allows_the_configured_site():
    http = client(cors_origins=f" {SITE}/ , http://localhost:5173")
    r = await http.options("/demo/chat", headers=preflight(SITE))
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == SITE
    r = await http.get("/health", headers={"origin": "http://localhost:5173"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"


async def test_cors_refuses_other_sites():
    http = client(cors_origins=SITE)
    r = await http.options("/demo/chat", headers=preflight("https://evil.example"))
    assert r.status_code == 400
    assert "access-control-allow-origin" not in r.headers


async def test_cors_is_off_by_default():
    r = await client().get("/health", headers={"origin": SITE})
    assert "access-control-allow-origin" not in r.headers


async def test_error_responses_carry_cors_headers():
    r = await client(cors_origins=SITE).post(
        "/demo/chat", json={"prompt": ""}, headers={"origin": SITE}
    )
    assert r.status_code == 400
    assert r.headers["access-control-allow-origin"] == SITE


async def test_metrics_open_in_dev_without_a_token():
    assert (await client(environment="dev").get("/metrics")).status_code == 200


async def test_metrics_hidden_in_production_without_a_token():
    assert (await client(environment="production").get("/metrics")).status_code == 404


@pytest.mark.parametrize("environment", ["dev", "production"])
async def test_metrics_token_is_required_once_set(environment):
    http = client(environment=environment, metrics_token="s3cret", admin_token="admin")
    for headers in ({}, {"authorization": "Bearer wrong"}, {"authorization": "Bearer admin"}):
        assert (await http.get("/metrics", headers=headers)).status_code == 401
    r = await http.get("/metrics", headers={"authorization": "Bearer s3cret"})
    assert r.status_code == 200


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
def test_hosted_database_url_is_adapted_for_asyncpg(scheme):
    url = f"{scheme}://user:p%40ss@db.example.com/neondb?sslmode=require&channel_binding=require"
    assert normalise_database_url(url) == (
        "postgresql+asyncpg://user:p%40ss@db.example.com/neondb?ssl=require"
    )


def test_other_database_urls_are_left_alone():
    local = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"
    assert normalise_database_url(local) == local
    assert normalise_database_url("sqlite+aiosqlite:///x.db") == "sqlite+aiosqlite:///x.db"


def test_database_pool_tests_connections_before_use():
    factory = make_session_factory("postgresql://u:p@db.example.com/neondb?sslmode=require")
    assert factory.kw["bind"].pool._pre_ping


def test_hosted_redis_url_uses_tls_and_checks_idle_connections():
    pool = build_redis("rediss://default:pw@redis.example.com:6379").connection_pool
    assert pool.connection_class.__name__ == "SSLConnection"
    assert pool.connection_kwargs["health_check_interval"] == 30
    assert pool.connection_kwargs["socket_timeout"] == 5


def test_mean_pool_averages_tokens_and_normalises():
    vector = mean_pool(np.array([[3.0, 0.0], [3.0, 8.0]], dtype=np.float32))
    assert vector.dtype == np.float32
    assert np.allclose(vector, [0.6, 0.8])
