import asyncio
import random

import pytest

from app.providers import MockProvider
from app.providers.base import ChatRequest, ProviderError
from app.routing.aliases import Target
from app.routing.fallback import FallbackRouter, NoProviderAvailable

REQ = ChatRequest(model="x", messages=[{"role": "user", "content": "hi"}])
CHAIN = [Target("a", "a-model"), Target("b", "b-model")]


def make(providers, **kw):
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    return FallbackRouter(providers, sleep=fake_sleep, rng=random.Random(1), **kw), sleeps


async def test_primary_success_does_not_touch_fallback():
    a, b = MockProvider("a", reply="from a"), MockProvider("b")
    router, sleeps = make({"a": a, "b": b})
    out = await router.chat(REQ, CHAIN)
    assert out.target.provider == "a" and out.attempts == 1
    assert (a.calls, b.calls, sleeps) == (1, 0, [])


@pytest.mark.parametrize("status", [503, 500, 429])
async def test_retryable_status_falls_back(status):
    a = MockProvider("a", failure_rate=1.0, failure_status=status)
    b = MockProvider("b", reply="from b")
    router, _ = make({"a": a, "b": b})
    out = await router.chat(REQ, CHAIN)
    assert out.target.provider == "b" and out.response.choices[0].message.content == "from b"
    assert out.response.model == "b-model"  # fallback gets its own model name
    assert out.attempts == 2


async def test_timeout_falls_back():
    a = MockProvider("a", latency_s=1.0)
    b = MockProvider("b")
    router, _ = make({"a": a, "b": b}, timeout_s=0.01)
    out = await router.chat(REQ, CHAIN)
    assert out.target.provider == "b"


async def test_provider_raised_timeout_falls_back():
    class Slow(MockProvider):
        async def chat(self, req):
            raise ProviderError("t", timeout=True)

    router, _ = make({"a": Slow("a"), "b": MockProvider("b")})
    assert (await router.chat(REQ, CHAIN)).target.provider == "b"


async def test_client_error_does_not_fall_back():
    a = MockProvider("a", failure_rate=1.0, failure_status=400)
    b = MockProvider("b")
    router, _ = make({"a": a, "b": b})
    with pytest.raises(ProviderError) as ei:
        await router.chat(REQ, CHAIN)
    assert ei.value.status_code == 400 and b.calls == 0


async def test_all_fail_raises_last_error():
    a = MockProvider("a", failure_rate=1.0, failure_status=503)
    b = MockProvider("b", failure_rate=1.0, failure_status=429)
    router, _ = make({"a": a, "b": b})
    with pytest.raises(ProviderError) as ei:
        await router.chat(REQ, CHAIN)
    assert ei.value.status_code == 429 and (a.calls, b.calls) == (1, 1)


async def test_unconfigured_providers_are_skipped():
    router, sleeps = make({"b": MockProvider("b")})
    out = await router.chat(REQ, CHAIN)
    assert out.target.provider == "b" and out.attempts == 1 and sleeps == []


async def test_nothing_configured_raises():
    router, _ = make({})
    with pytest.raises(NoProviderAvailable):
        await router.chat(REQ, CHAIN)


async def test_backoff_is_jittered_exponential_and_capped():
    chain = [Target(n, "m") for n in "abcde"]
    providers = {n: MockProvider(n, failure_rate=1.0) for n in "abcd"} | {"e": MockProvider("e")}
    router, sleeps = make(providers, backoff_base_s=0.1, backoff_max_s=0.25)
    await router.chat(REQ, chain)
    assert len(sleeps) == 4
    ceilings = [0.1, 0.2, 0.25, 0.25]
    assert all(0 <= s <= c for s, c in zip(sleeps, ceilings, strict=True))
    assert len(set(sleeps)) > 1  # jitter, not a fixed delay


async def test_timeout_cancels_slow_call_promptly():
    loop = asyncio.get_running_loop()
    started = loop.time()
    router, _ = make({"a": MockProvider("a", latency_s=5), "b": MockProvider("b")}, timeout_s=0.02)
    await router.chat(REQ, CHAIN)
    assert loop.time() - started < 1
