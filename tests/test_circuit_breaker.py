import asyncio
import random

import pytest

from app.providers import MockProvider
from app.providers.base import ChatRequest, ProviderError
from app.routing.aliases import Target
from app.routing.circuit_breaker import BreakerState, InMemoryCircuitBreaker
from app.routing.fallback import AllCircuitsOpen, FallbackRouter

REQ = ChatRequest(model="x", messages=[{"role": "user", "content": "hi"}])
CHAIN = [Target("a", "a-m"), Target("b", "b-m")]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make_breaker():
    clock = Clock()
    return InMemoryCircuitBreaker(failure_threshold=3, recovery_timeout_s=10, clock=clock), clock


def trip(b, name="a"):
    for _ in range(3):
        b.record_failure(name)


def test_opens_after_n_consecutive_failures():
    b, _ = make_breaker()
    for _ in range(2):
        b.record_failure("a")
    assert b.state("a") is BreakerState.CLOSED and b.allow("a")
    b.record_failure("a")
    assert b.state("a") is BreakerState.OPEN and not b.allow("a")


def test_success_resets_consecutive_count():
    b, _ = make_breaker()
    b.record_failure("a")
    b.record_failure("a")
    b.record_success("a")
    b.record_failure("a")
    b.record_failure("a")
    assert b.state("a") is BreakerState.CLOSED


def test_providers_are_independent():
    b, _ = make_breaker()
    trip(b)
    assert not b.allow("a") and b.allow("b")


def test_half_open_after_timeout_allows_single_probe():
    b, clock = make_breaker()
    trip(b)
    clock.t = 9.9
    assert not b.allow("a")
    clock.t = 10
    assert b.state("a") is BreakerState.HALF_OPEN
    assert b.allow("a") and not b.allow("a")  # one probe in flight, the rest are refused


def test_probe_success_closes():
    b, clock = make_breaker()
    trip(b)
    clock.t = 10
    assert b.allow("a")
    b.record_success("a")
    assert b.state("a") is BreakerState.CLOSED and b.allow("a")


def test_probe_failure_reopens_and_restarts_timer():
    b, clock = make_breaker()
    trip(b)
    clock.t = 10
    assert b.allow("a")
    b.record_failure("a")
    assert b.state("a") is BreakerState.OPEN
    clock.t = 19.9
    assert not b.allow("a")  # timer restarted at t=10
    clock.t = 20
    assert b.allow("a")


def test_released_probe_slot_can_be_reused():
    b, clock = make_breaker()
    trip(b)
    clock.t = 10
    assert b.allow("a")
    b.release("a")  # e.g. client disconnected mid-probe
    assert b.allow("a")


def test_stale_success_does_not_close_open_breaker():
    b, _ = make_breaker()
    trip(b)
    b.record_success("a")
    assert b.state("a") is BreakerState.OPEN


def make_router(providers, breaker):
    async def no_sleep(_):
        pass

    return FallbackRouter(providers, sleep=no_sleep, rng=random.Random(1), breaker=breaker)


async def test_router_opens_breaker_skips_provider_then_probes_and_recovers():
    breaker, clock = make_breaker()
    a = MockProvider("a", failure_rate=1.0)
    b = MockProvider("b")
    router = make_router({"a": a, "b": b}, breaker)

    for _ in range(3):  # three failures against a, each served by b
        assert (await router.chat(REQ, CHAIN)).target.provider == "b"
    assert breaker.state("a") is BreakerState.OPEN and a.calls == 3

    out = await router.chat(REQ, CHAIN)  # open: a is skipped entirely
    assert out.target.provider == "b" and a.calls == 3 and out.attempts == 1

    clock.t = 10  # half-open: one probe goes to a; it still fails, so it re-opens
    await router.chat(REQ, CHAIN)
    assert a.calls == 4 and breaker.state("a") is BreakerState.OPEN

    a.failure_rate = 0.0  # provider heals
    clock.t = 20
    assert (await router.chat(REQ, CHAIN)).target.provider == "a"
    assert breaker.state("a") is BreakerState.CLOSED


async def test_client_error_does_not_trip_breaker():
    breaker, _ = make_breaker()
    a = MockProvider("a", failure_rate=1.0, failure_status=400)
    router = make_router({"a": a}, breaker)
    for _ in range(5):
        with pytest.raises(ProviderError):
            await router.chat(REQ, CHAIN)
    assert breaker.state("a") is BreakerState.CLOSED


async def test_all_open_raises():
    breaker, _ = make_breaker()
    router = make_router({"a": MockProvider("a", failure_rate=1.0)}, breaker)
    for _ in range(3):
        with pytest.raises(ProviderError):
            await router.chat(REQ, CHAIN)
    with pytest.raises(AllCircuitsOpen):
        await router.chat(REQ, CHAIN)


async def test_cancelled_probe_releases_slot():
    breaker, clock = make_breaker()
    trip(breaker)
    clock.t = 10
    router = make_router({"a": MockProvider("a", latency_s=5)}, breaker)
    task = asyncio.create_task(router.chat(REQ, CHAIN))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert breaker.allow("a")  # slot was returned, breaker is not wedged
