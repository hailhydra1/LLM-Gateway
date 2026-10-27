import fakeredis
import httpx
from prometheus_client.parser import text_string_to_metric_families

from app.cache.semantic import SemanticCache
from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider
from app.routing.aliases import Target
from tests.test_cache import FakeEmbedder, body

AUTH = {"authorization": "Bearer test-key"}
BODY = {"model": "chain", "messages": [{"role": "user", "content": "hi"}]}


def make(cache=None, **settings):
    primary, backup = MockProvider(name="primary"), MockProvider(name="backup")
    app = create_app(
        Settings(backoff_base_s=0, **settings),
        providers={"primary": primary, "backup": backup},
        aliases={"chain": [Target("primary", "m1"), Target("backup", "m2")]},
        cache=cache,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return http, primary, backup


async def scrape(http) -> dict[tuple[str, tuple], float]:
    """/metrics as {(sample name, sorted label items): value}."""
    r = await http.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    return {
        (s.name, tuple(sorted(s.labels.items()))): s.value
        for family in text_string_to_metric_families(r.text)
        for s in family.samples
    }


def sample(metrics, name, **labels) -> float:
    return metrics.get((name, tuple(sorted(labels.items()))), 0.0)


async def test_request_count_and_latency_histogram_by_provider_and_status():
    http, _, _ = make()
    for _ in range(3):
        await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    await http.post("/v1/chat/completions", json={**BODY, "model": "nope"}, headers=AUTH)

    m = await scrape(http)
    assert sample(m, "gateway_requests_total", provider="primary", status="200") == 3
    assert sample(m, "gateway_requests_total", provider="none", status="404") == 1
    assert sample(m, "gateway_request_duration_seconds_count", provider="primary") == 3
    assert sample(m, "gateway_request_duration_seconds_bucket", provider="primary", le="+Inf") == 3


async def test_unauthenticated_requests_are_counted_too():
    http, _, _ = make()
    await http.post("/v1/chat/completions", json=BODY)
    m = await scrape(http)
    assert sample(m, "gateway_requests_total", provider="none", status="401") == 1


async def test_fallback_counted_when_primary_fails():
    http, primary, _ = make()
    primary.down = True
    r = await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    assert r.headers["x-gateway-provider"] == "backup"

    m = await scrape(http)
    assert sample(m, "gateway_fallbacks_total", from_provider="primary", to_provider="backup") == 1
    assert sample(m, "gateway_requests_total", provider="backup", status="200") == 1


async def test_no_fallback_counted_on_first_try_success():
    http, _, _ = make()
    await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    m = await scrape(http)
    assert not [k for k in m if k[0] == "gateway_fallbacks_total"]


async def test_circuit_breaker_state_exposed_and_moves():
    http, primary, _ = make(breaker_failure_threshold=2)
    m = await scrape(http)
    assert sample(m, "gateway_circuit_breaker_state", provider="primary", state="closed") == 1
    assert sample(m, "gateway_circuit_breaker_state", provider="primary", state="open") == 0

    primary.down = True
    for _ in range(2):
        await http.post("/v1/chat/completions", json=BODY, headers=AUTH)

    m = await scrape(http)
    assert sample(m, "gateway_circuit_breaker_state", provider="primary", state="open") == 1
    assert sample(m, "gateway_circuit_breaker_state", provider="primary", state="closed") == 0
    assert sample(m, "gateway_circuit_breaker_state", provider="backup", state="closed") == 1


async def test_cache_hits_misses_and_ratio():
    cache = SemanticCache(
        fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()), FakeEmbedder(), 0.95, 3600
    )
    http, _, _ = make(cache=cache)
    question = "What is the capital of France?"
    for _ in range(2):  # miss, then hit
        await http.post("/v1/chat/completions", json=body(question, model="chain"), headers=AUTH)

    m = await scrape(http)
    assert sample(m, "gateway_cache_lookups_total", result="miss") == 1
    assert sample(m, "gateway_cache_lookups_total", result="hit") == 1
    assert sample(m, "gateway_cache_hit_ratio") == 0.5
    assert sample(m, "gateway_requests_total", provider="cache", status="200") == 1


async def test_cache_ratio_absent_before_any_lookup():
    http, _, _ = make()
    m = await scrape(http)
    assert not [k for k in m if k[0] == "gateway_cache_hit_ratio"]


async def test_apps_do_not_share_metrics():
    http1, _, _ = make()
    http2, _, _ = make()
    await http1.post("/v1/chat/completions", json=BODY, headers=AUTH)
    assert sample(await scrape(http1), "gateway_requests_total", provider="primary", status="200")
    assert not sample(
        await scrape(http2), "gateway_requests_total", provider="primary", status="200"
    )
