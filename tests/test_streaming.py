import httpx
import pytest
from openai import AsyncOpenAI

from app.config import Settings
from app.main import create_app
from app.providers import MockProvider
from app.providers.base import ChatRequest, ProviderError
from app.routing.aliases import Target
from app.routing.circuit_breaker import BreakerState, InMemoryCircuitBreaker
from app.routing.fallback import FallbackRouter

MSG = [{"role": "user", "content": "x"}]
REQ = ChatRequest(model="x", messages=MSG, stream=True)
CHAIN = [Target("a", "a-m"), Target("b", "b-m")]


class DiesMidStream(MockProvider):
    """Emits `good` chunks, then fails: the case where fallback must NOT happen."""

    def __init__(self, name, good=2, status=503):
        super().__init__(name, reply="one two three four")
        self.good, self.status = good, status

    async def stream(self, req):
        n = 0
        async for chunk in super().stream(req):
            if n == self.good:
                raise ProviderError(f"{self.name} died", status_code=self.status)
            n += 1
            yield chunk


def make_client(a, b, **settings) -> AsyncOpenAI:
    aliases = {"fast": CHAIN}
    app = create_app(
        Settings(backoff_base_s=0, **settings), providers={"a": a, "b": b}, aliases=aliases
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return AsyncOpenAI(base_url="http://gw/v1", api_key="test-key", http_client=http, max_retries=0)


async def collect(stream) -> str:
    return "".join([c.choices[0].delta.content or "" async for c in stream if c.choices])


async def test_openai_client_streams_successfully():
    client = make_client(MockProvider("a", reply="hello streaming world"), MockProvider("b"))
    stream = await client.chat.completions.create(model="fast", messages=MSG, stream=True)
    chunks = [c async for c in stream]
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == "hello streaming world"
    assert chunks[0].choices[0].delta.role == "assistant"
    assert chunks[-1].choices[0].finish_reason == "stop"


async def test_stream_response_headers_and_framing():
    a, b = MockProvider("a", reply="hi there"), MockProvider("b")
    app = create_app(Settings(), providers={"a": a, "b": b}, aliases={"fast": CHAIN})
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gw", headers={"authorization": "Bearer test-key"}
    ) as c:
        r = await c.post(
            "/v1/chat/completions", json={"model": "fast", "messages": MSG, "stream": True}
        )
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-gateway-provider"] == "a"
    events = [e for e in r.text.split("\n\n") if e]
    assert all(e.startswith("data: ") for e in events)
    assert events[-1] == "data: [DONE]"


async def test_failure_before_first_chunk_falls_back():
    client = make_client(
        MockProvider("a", failure_rate=1.0, failure_status=503), MockProvider("b", reply="from b")
    )
    raw = await client.chat.completions.with_raw_response.create(
        model="fast", messages=MSG, stream=True
    )
    assert raw.headers["x-gateway-provider"] == "b"
    assert await collect(raw.parse()) == "from b"


async def test_failure_after_first_chunk_does_not_fall_back():
    a, b = DiesMidStream("a"), MockProvider("b", reply="from b")
    app = create_app(Settings(), providers={"a": a, "b": b}, aliases={"fast": CHAIN})
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gw", headers={"authorization": "Bearer test-key"}
    ) as c:
        r = await c.post(
            "/v1/chat/completions", json={"model": "fast", "messages": MSG, "stream": True}
        )
    assert r.status_code == 200 and r.headers["x-gateway-provider"] == "a"
    assert b.calls == 0
    assert "from b" not in r.text
    assert "[DONE]" not in r.text
    assert '"error"' in r.text.split("\n\n")[-2]  # last event is the in-band error


async def test_client_error_before_first_chunk_is_not_retried():
    b = MockProvider("b")
    client = make_client(MockProvider("a", failure_rate=1.0, failure_status=400), b)
    with pytest.raises(Exception) as ei:
        await client.chat.completions.create(model="fast", messages=MSG, stream=True)
    assert getattr(ei.value, "status_code", None) == 400 and b.calls == 0


async def test_all_fail_before_first_chunk_is_json_error():
    client = make_client(MockProvider("a", failure_rate=1.0), MockProvider("b", failure_rate=1.0))
    with pytest.raises(Exception) as ei:
        await client.chat.completions.create(model="fast", messages=MSG, stream=True)
    assert getattr(ei.value, "status_code", None) == 502


async def test_first_chunk_timeout_falls_back():
    client = make_client(
        MockProvider("a", latency_s=5), MockProvider("b", reply="from b"), provider_timeout_s=0.02
    )
    assert (
        await collect(await client.chat.completions.create(model="fast", messages=MSG, stream=True))
        == "from b"
    )


# --- router-level: circuit breaker bookkeeping for streams ---


def router_for(providers):
    breaker = InMemoryCircuitBreaker(failure_threshold=1)
    return FallbackRouter(providers, breaker=breaker), breaker


async def test_mid_stream_failure_counts_against_breaker():
    router, breaker = router_for({"a": DiesMidStream("a")})
    result = await router.stream(REQ, CHAIN)
    with pytest.raises(ProviderError):
        async for _ in result.chunks:
            pass
    assert breaker.state("a") is BreakerState.OPEN


async def test_completed_stream_counts_as_success_and_early_close_releases():
    router, breaker = router_for({"a": MockProvider("a", reply="one two three")})
    result = await router.stream(REQ, CHAIN)
    async for _ in result.chunks:
        pass
    assert breaker.state("a") is BreakerState.CLOSED

    # Abandoned stream (client disconnect): generator closed early, no verdict, no wedge.
    result = await router.stream(REQ, CHAIN)
    await anext(result.chunks)
    await result.chunks.aclose()
    assert breaker.allow("a")


async def test_empty_stream_is_treated_as_failure_and_falls_back():
    class Empty(MockProvider):
        async def stream(self, req):
            return
            yield  # pragma: no cover

    router, _ = router_for({"a": Empty("a"), "b": MockProvider("b", reply="ok")})
    result = await router.stream(REQ, CHAIN)
    assert result.target.provider == "b"
