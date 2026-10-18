import httpx
import pytest
from openai import APIStatusError, AsyncOpenAI

from app.config import Settings
from app.main import create_app
from app.providers import MockProvider
from app.providers.base import ProviderError
from app.routing.aliases import Target

MSG = [{"role": "user", "content": "x"}]
ALIASES = {"fast": [Target("mock", "mock-fast")], "ghost": [Target("missing", "x")]}


def make_client(provider: MockProvider) -> AsyncOpenAI:
    app = create_app(Settings(backoff_base_s=0), providers={"mock": provider}, aliases=ALIASES)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return AsyncOpenAI(base_url="http://gw/v1", api_key="test-key", http_client=http, max_retries=0)


async def test_official_openai_client_gets_valid_response():
    client = make_client(MockProvider(reply="hello from mock"))
    out = await client.chat.completions.create(
        model="fast", messages=[{"role": "user", "content": "hi there"}], temperature=0
    )
    assert out.choices[0].message.content == "hello from mock"
    assert out.choices[0].finish_reason == "stop"
    assert out.usage.total_tokens == 2 + 3


async def test_alias_is_mapped_to_provider_model():
    seen = []

    class Spy(MockProvider):
        async def chat(self, req):
            seen.append(req.model)
            return await super().chat(req)

    await make_client(Spy()).chat.completions.create(
        model="fast", messages=[{"role": "user", "content": "x"}]
    )
    assert seen == ["mock-fast"]


async def test_unknown_alias_is_404_openai_error():
    client = make_client(MockProvider())
    with pytest.raises(APIStatusError) as ei:
        await client.chat.completions.create(model="nope", messages=MSG)
    assert ei.value.status_code == 404
    assert ei.value.code == "model_not_found"


async def test_missing_messages_field_is_400():
    app = create_app(
        Settings(backoff_base_s=0), providers={"mock": MockProvider()}, aliases=ALIASES
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gw", headers={"authorization": "Bearer test-key"}
    ) as c:
        r = await c.post("/v1/chat/completions", json={"model": "fast"})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"


async def test_unconfigured_provider_is_503():
    client = make_client(MockProvider())
    with pytest.raises(APIStatusError) as ei:
        await client.chat.completions.create(model="ghost", messages=MSG)
    assert ei.value.status_code == 503


@pytest.mark.parametrize(("upstream", "expected"), [(400, 400), (503, 502), (None, 502)])
async def test_upstream_errors_are_mapped(upstream, expected):
    client = make_client(MockProvider(failure_rate=1.0, failure_status=upstream))
    with pytest.raises(APIStatusError) as ei:
        await client.chat.completions.create(model="fast", messages=MSG)
    assert ei.value.status_code == expected


async def test_upstream_timeout_is_504():
    class Slow(MockProvider):
        async def chat(self, req):
            raise ProviderError("timeout", timeout=True)

    client = make_client(Slow())
    with pytest.raises(APIStatusError) as ei:
        await client.chat.completions.create(model="fast", messages=MSG)
    assert ei.value.status_code == 504


def _fallback_client(a: MockProvider, b: MockProvider) -> AsyncOpenAI:
    aliases = {"fast": [Target("a", "a-m"), Target("b", "b-m")]}
    app = create_app(Settings(backoff_base_s=0), providers={"a": a, "b": b}, aliases=aliases)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return AsyncOpenAI(base_url="http://gw/v1", api_key="test-key", http_client=http, max_retries=0)


async def test_provider_header_reports_fallback_provider():
    client = _fallback_client(
        MockProvider("a", failure_rate=1.0, failure_status=503), MockProvider("b", reply="B")
    )
    raw = await client.chat.completions.with_raw_response.create(model="fast", messages=MSG)
    assert raw.headers["x-gateway-provider"] == "b"
    assert raw.parse().choices[0].message.content == "B"


async def test_no_fallback_on_400_through_api():
    b = MockProvider("b")
    client = _fallback_client(MockProvider("a", failure_rate=1.0, failure_status=400), b)
    with pytest.raises(APIStatusError) as ei:
        await client.chat.completions.create(model="fast", messages=MSG)
    assert ei.value.status_code == 400 and b.calls == 0


async def test_all_circuits_open_is_503():
    app = create_app(
        Settings(backoff_base_s=0, breaker_failure_threshold=1),
        providers={"mock": MockProvider(failure_rate=1.0)},
        aliases=ALIASES,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    client = AsyncOpenAI(
        base_url="http://gw/v1", api_key="test-key", http_client=http, max_retries=0
    )
    with pytest.raises(APIStatusError) as first:
        await client.chat.completions.create(model="fast", messages=MSG)
    assert first.value.status_code == 502  # the failure that tripped the breaker
    with pytest.raises(APIStatusError) as second:
        await client.chat.completions.create(model="fast", messages=MSG)
    assert second.value.status_code == 503 and second.value.code == "providers_unavailable"
