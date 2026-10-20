import asyncio

import fakeredis
import httpx
import pytest

from app.auth.store import InMemoryKeyStore
from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider
from app.ratelimit.limiter import RedisRateLimiter

BODY = {"model": "mock", "messages": [{"role": "user", "content": "hi"}]}
AUTH = {"authorization": "Bearer key-a"}


def make(rpm=3, tpd=0, redis=None):
    redis = redis or fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    limiter = RedisRateLimiter(redis, rpm, tpd)
    app = create_app(
        Settings(),
        providers={"mock": MockProvider()},
        key_store=InMemoryKeyStore(("key-a", "key-b")),
        rate_limiter=limiter,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return http, redis


async def post(http, key="key-a", **extra):
    return await http.post(
        "/v1/chat/completions", json={**BODY, **extra}, headers={"authorization": f"Bearer {key}"}
    )


async def test_over_limit_gets_429_with_headers():
    http, _ = make(rpm=2)
    assert (await post(http)).status_code == 200
    assert (await post(http)).status_code == 200
    r = await post(http)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limit_exceeded"
    assert r.json()["error"]["type"] == "rate_limit_error"
    assert 1 <= int(r.headers["retry-after"]) <= 60
    assert r.headers["x-ratelimit-limit-requests"] == "2"
    assert r.headers["x-ratelimit-remaining-requests"] == "0"


async def test_success_responses_carry_remaining_count():
    http, _ = make(rpm=3)
    first = await post(http)
    second = await post(http)
    assert first.headers["x-ratelimit-limit-requests"] == "3"
    assert first.headers["x-ratelimit-remaining-requests"] == "2"
    assert second.headers["x-ratelimit-remaining-requests"] == "1"
    assert first.headers["x-ratelimit-reset-requests"].endswith("s")


async def test_limits_are_per_key():
    http, _ = make(rpm=1)
    assert (await post(http, "key-a")).status_code == 200
    assert (await post(http, "key-a")).status_code == 429
    assert (await post(http, "key-b")).status_code == 200


async def test_streaming_requests_are_limited_and_get_headers():
    http, _ = make(rpm=1)
    r = await post(http, stream=True)
    assert r.status_code == 200
    assert r.headers["x-ratelimit-remaining-requests"] == "0"
    assert (await post(http, stream=True)).status_code == 429


async def test_unauthenticated_requests_do_not_touch_the_limiter():
    http, redis = make(rpm=1)
    assert (await http.post("/v1/chat/completions", json=BODY)).status_code == 401
    assert await redis.keys("*") == []


async def test_window_slides_instead_of_resetting_on_the_minute():
    """Slots free up one by one as old requests age out of the 60 s window."""
    http, redis = make(rpm=2)
    await post(http)
    await post(http)
    assert (await post(http)).status_code == 429
    # Age the oldest entry out of the window by rewriting its score 61 s into the past.
    (key,) = await redis.keys("rl:rpm:*")
    ((oldest, _),) = await redis.zrange(key, 0, 0, withscores=True)
    await redis.zadd(key, {oldest: 0})
    assert (await post(http)).status_code == 200
    assert (await post(http)).status_code == 429  # only one slot freed, not both


async def test_concurrent_requests_never_over_admit():
    http, _ = make(rpm=10)
    results = await asyncio.gather(*(post(http) for _ in range(50)))
    codes = [r.status_code for r in results]
    assert codes.count(200) == 10
    assert codes.count(429) == 40


async def test_limiter_is_atomic_under_parallel_calls():
    """Same property one layer down, without HTTP in between."""
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), max_connections=500)
    limiter = RedisRateLimiter(redis, 25)
    results = await asyncio.gather(*(limiter.check(1) for _ in range(200)))
    assert sum(r.allowed for r in results) == 25


async def test_daily_token_budget_blocks_once_spent():
    http, _ = make(rpm=100, tpd=1)
    first = await post(http)
    assert first.status_code == 200
    assert first.headers["x-ratelimit-limit-tokens"] == "1"
    r = await post(http)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "token_quota_exceeded"
    assert int(r.headers["retry-after"]) >= 1


async def test_denied_by_tokens_does_not_consume_a_request_slot():
    http, redis = make(rpm=100, tpd=1)
    await post(http)
    before = await redis.zcard((await redis.keys("rl:rpm:*"))[0])
    await post(http)  # denied: budget spent
    assert await redis.zcard((await redis.keys("rl:rpm:*"))[0]) == before


async def test_token_usage_is_recorded_against_the_key():
    http, redis = make(rpm=100, tpd=10_000)
    r = await post(http)
    used = r.json()["usage"]["total_tokens"]
    (tokens_key,) = await redis.keys("rl:tpd:1:*")
    assert int(await redis.get(tokens_key)) == used
    after = await post(http)
    assert after.headers["x-ratelimit-remaining-tokens"] == str(10_000 - used)


async def test_fails_open_when_redis_is_down():
    class Down(RedisRateLimiter):
        async def check(self, key_id):
            raise ConnectionError("redis is down")

        async def record_tokens(self, key_id, tokens):
            raise ConnectionError("redis is down")

    app = create_app(
        Settings(),
        providers={"mock": MockProvider()},
        rate_limiter=Down(fakeredis.FakeAsyncRedis(), 1),
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    assert (await post(http, "test-key")).status_code == 200


@pytest.mark.parametrize("path", ["/health"])
async def test_public_routes_are_not_limited(path):
    http, _ = make(rpm=1)
    for _ in range(3):
        assert (await http.get(path)).status_code == 200
