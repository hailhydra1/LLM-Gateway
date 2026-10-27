import asyncio

import fakeredis
import httpx
import numpy as np

from app.cache.embedder import Embedder
from app.cache.semantic import SemanticCache
from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider
from app.requestlog.store import InMemoryRequestLogStore
from app.routing.aliases import Target

AUTH = {"authorization": "Bearer test-key"}


def unit(*xs: float) -> np.ndarray:
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


class FakeEmbedder(Embedder):
    """Hand-placed vectors, so similarity is known exactly (no model download).
    Same question -> same vector; the paraphrase is ~0.99 away; the other topic is orthogonal."""

    VECTORS = {
        "user: what is the capital of france?": unit(1, 0, 0),
        "user: capital of france?": unit(1, 0.1, 0),
        "user: how do i bake bread?": unit(0, 0, 1),
    }

    async def embed(self, text: str) -> np.ndarray:
        return self.VECTORS[text.lower()]


class BrokenEmbedder(Embedder):
    async def embed(self, text: str) -> np.ndarray:
        raise RuntimeError("model failed to load")


def make(embedder=None, threshold=0.95, ttl_s=3600):
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    cache = SemanticCache(redis, embedder or FakeEmbedder(), threshold, ttl_s)
    provider = MockProvider(reply="Paris")
    store = InMemoryRequestLogStore()
    app = create_app(
        Settings(),
        providers={"mock": provider},
        aliases={"fast": [Target("mock", "mock-model")], "smart": [Target("mock", "mock-model")]},
        request_log_store=store,
        cache=cache,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return app, http, provider, redis, store


def body(content, model="fast", **extra):
    return {
        "model": model,
        "temperature": 0,
        "messages": [{"role": "user", "content": content}],
        **extra,
    }


async def ask(http, content, **kw):
    return await http.post("/v1/chat/completions", json=body(content, **kw), headers=AUTH)


async def test_exact_repeat_is_a_hit_and_skips_the_provider():
    app, http, provider, _, _ = make()
    first = await ask(http, "What is the capital of France?")
    second = await ask(http, "What is the capital of France?")
    assert first.headers["x-gateway-cache"] == "miss"
    assert second.headers["x-gateway-cache"] == "hit"
    assert second.json() == first.json()
    assert provider.calls == 1


async def test_paraphrase_above_threshold_is_a_hit():
    _, http, provider, _, _ = make()
    await ask(http, "What is the capital of France?")
    r = await ask(http, "Capital of France?")  # similarity ~0.995
    assert r.headers["x-gateway-cache"] == "hit"
    assert provider.calls == 1


async def test_different_question_is_a_miss():
    _, http, provider, _, _ = make()
    await ask(http, "What is the capital of France?")
    r = await ask(http, "How do I bake bread?")
    assert r.headers["x-gateway-cache"] == "miss"
    assert provider.calls == 2


async def test_threshold_decides_paraphrase_hit():
    _, http, provider, _, _ = make(threshold=0.999)
    await ask(http, "What is the capital of France?")
    r = await ask(http, "Capital of France?")
    assert r.headers["x-gateway-cache"] == "miss"


async def test_only_temperature_zero_non_streaming_is_cached():
    _, http, provider, redis, _ = make()
    q = "What is the capital of France?"
    for extra in ({"temperature": 0.7}, {"temperature": None}, {"stream": True}):
        r = await ask(http, q, **extra)
        assert "x-gateway-cache" not in r.headers
    assert await redis.dbsize() == 0
    assert provider.calls == 3


async def test_entries_do_not_cross_aliases_or_params():
    _, http, provider, _, _ = make()
    q = "What is the capital of France?"
    await ask(http, q)
    assert (await ask(http, q, model="smart")).headers["x-gateway-cache"] == "miss"
    assert (await ask(http, q, max_tokens=5)).headers["x-gateway-cache"] == "miss"
    assert (await ask(http, q)).headers["x-gateway-cache"] == "hit"


async def test_entries_expire_with_ttl():
    _, http, _, redis, _ = make(ttl_s=60)
    await ask(http, "What is the capital of France?")
    (key,) = [k async for k in redis.scan_iter(match="sc:fast:*")]
    assert 0 < await redis.ttl(key) <= 60


async def test_hit_is_logged_with_cache_hit_and_no_spend():
    app, http, _, _, store = make()
    await ask(http, "What is the capital of France?")
    await ask(http, "What is the capital of France?")
    await app.state.request_logger.flush()
    miss, hit = store.rows
    assert (miss.cache_hit, hit.cache_hit) == (False, True)
    assert hit.status == 200 and hit.provider == "mock"
    assert hit.prompt_tokens == 0 and hit.completion_tokens == 0 and hit.cost_usd == 0


async def test_broken_cache_fails_open():
    _, http, provider, _, _ = make(embedder=BrokenEmbedder())
    r = await ask(http, "What is the capital of France?")
    assert r.status_code == 200
    assert "x-gateway-cache" not in r.headers
    assert provider.calls == 1


class CountingEmbedder(Embedder):
    def __init__(self):
        self.calls = 0

    async def embed(self, text: str) -> np.ndarray:
        self.calls += 1
        return unit(1, 0, 0)


async def test_startup_warms_the_embedder_in_the_background():
    embedder = CountingEmbedder()
    app, *_ = make(embedder=embedder)
    async with app.router.lifespan_context(app):
        for _ in range(50):  # the warm-up is a background task: give it a few loop turns
            if embedder.calls:
                break
            await asyncio.sleep(0.01)
    assert embedder.calls == 1


async def test_a_failing_warm_up_does_not_stop_startup():
    app, *_ = make(embedder=BrokenEmbedder())
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.05)
