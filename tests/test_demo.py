import asyncio

import fakeredis
import httpx
import numpy as np

from app.cache.embedder import Embedder
from app.cache.semantic import SemanticCache
from app.config import Settings
from app.demo.examples import EXAMPLES, find_example
from app.demo.store import DemoStore
from app.main import create_app
from app.providers.mock import MockProvider
from app.routing.aliases import Target

CAPITAL = "What is the capital of France?"
CHAIN = [Target("groq", "openai/gpt-oss-20b"), Target("gemini", "gemini-3.5-flash")]
SESSION = "visitor-session-1"


def unit(*xs: float) -> np.ndarray:
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


class FakeEmbedder(Embedder):
    """Looks only at the visitor's line (the demo prepends a fixed system message)."""

    VECTORS = {
        "what is the capital of france?": unit(1, 0, 0),
        "capital of france?": unit(1, 0.1, 0),
        "why is the sky blue?": unit(0, 0, 1),
    }

    async def embed(self, text: str) -> np.ndarray:
        return self.VECTORS[text.rsplit("user: ", 1)[1].lower()]


class BrokenStore(DemoStore):
    async def acquire(self, ip):
        raise ConnectionError("redis is down")

    async def set_outage(self, session_id, enabled):
        raise ConnectionError("redis is down")

    async def outage_active(self, session_id):
        raise ConnectionError("redis is down")


def make(cache=False, chain=None, store_cls=DemoStore, **settings):
    settings = Settings(backoff_base_s=0, backoff_max_s=0, **settings)
    providers = {
        "groq": MockProvider(name="groq", reply="from groq"),
        "gemini": MockProvider(name="gemini", reply="from gemini"),
    }
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    store = store_cls(
        redis,
        settings.demo_ip_daily_limit,
        settings.demo_global_daily_cap,
        settings.demo_outage_ttl_s,
    )
    semantic = SemanticCache(redis, FakeEmbedder(), 0.95, 3600) if cache else None
    app = create_app(
        settings,
        providers=providers,
        aliases={"fast": chain or CHAIN},
        cache=semantic,
        demo_store=store,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return app, http, providers, redis


async def chat(http, prompt=CAPITAL, session=None, ip=None):
    body = {"prompt": prompt, **({"session_id": session} if session else {})}
    headers = {"x-forwarded-for": ip} if ip else {}
    r = await http.post("/demo/chat", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def outage(http, enabled, session=SESSION):
    r = await http.post("/demo/outage", json={"session_id": session, "enabled": enabled})
    assert r.status_code == 200, r.text
    return r.json()


# ---- live path ----


async def test_live_answer_needs_no_api_key_and_reports_the_details():
    _, http, providers, _ = make()
    d = await chat(http)
    assert d["source"] == "live" and d["answer"] == "from groq"
    assert d["provider"] == "groq" and d["model"] == "openai/gpt-oss-20b"
    assert d["cache"] is None and d["outage"] is False and d["failed_over_from"] is None
    assert d["completion_tokens"] == 2 and d["prompt_tokens"] > 0
    assert d["cost_usd"] > 0
    assert d["latency_ms"] >= 0
    assert (d["ip_limit"], d["ip_remaining"]) == (10, 9)
    assert providers["groq"].calls == 1


async def test_repeat_and_paraphrase_hit_the_cache_without_calling_a_provider():
    _, http, providers, _ = make(cache=True)
    first = await chat(http)
    again = await chat(http)
    paraphrase = await chat(http, "Capital of France?")
    other = await chat(http, "Why is the sky blue?")
    assert first["cache"] == "miss" and first["cost_usd"] > 0
    for hit in (again, paraphrase):
        assert hit["cache"] == "hit" and hit["answer"] == "from groq"
        assert hit["cost_usd"] == 0 and hit["prompt_tokens"] == 0 and hit["completion_tokens"] == 0
    assert other["cache"] == "miss"
    assert providers["groq"].calls == 2


async def test_unknown_demo_alias_is_a_friendly_response_not_an_error():
    _, http, _, _ = make(demo_alias="nope")
    d = await chat(http)
    assert d["source"] == "example" and d["reason"] == "providers_down"


# ---- limits ----


async def test_ip_limit_serves_the_saved_example_and_stops_calling_providers():
    _, http, providers, _ = make(demo_ip_daily_limit=2)
    await chat(http)
    await chat(http)
    d = await chat(http)
    assert d["source"] == "example" and d["reason"] == "ip"
    assert d["answer"] == find_example(CAPITAL).answer
    assert "free live requests" in d["notice"] and "saved example" in d["notice"]
    assert (d["ip_limit"], d["ip_remaining"]) == (2, 0)
    assert d["provider"] is None
    assert providers["groq"].calls == 2


async def test_prompt_without_a_saved_answer_gets_a_notice_and_the_examples():
    _, http, providers, _ = make(demo_ip_daily_limit=1)
    await chat(http)
    d = await chat(http, "Tell me a joke about databases")
    assert d["source"] == "none" and d["answer"] is None
    assert d["reason"] == "ip" and "example prompts" in d["notice"]
    assert d["examples"] == [e.prompt for e in EXAMPLES]
    assert providers["groq"].calls == 1


async def test_ips_are_counted_separately_and_the_global_cap_covers_everyone():
    _, http, providers, _ = make(
        demo_ip_daily_limit=1, demo_global_daily_cap=2, demo_trusted_proxy_hops=1
    )
    assert (await chat(http, ip="1.1.1.1"))["source"] == "live"
    assert (await chat(http, ip="1.1.1.1"))["reason"] == "ip"
    assert (await chat(http, ip="2.2.2.2"))["source"] == "live"
    d = await chat(http, ip="3.3.3.3")  # a fresh visitor, but the demo is full
    assert d["source"] == "example" and d["reason"] == "global"
    assert "all visitors" in d["notice"]
    assert providers["groq"].calls == 2


async def test_a_request_refused_by_the_global_cap_does_not_use_up_the_visitors_allowance():
    _, _, _, redis = make(demo_global_daily_cap=0)
    store = DemoStore(redis, ip_daily_limit=5, global_daily_cap=0, outage_ttl_s=60)
    result = await store.acquire("9.9.9.9")
    assert not result.allowed and result.reason == "global"
    assert result.ip_remaining == 5


async def test_parallel_requests_never_exceed_the_limits():
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    store = DemoStore(redis, ip_daily_limit=10, global_daily_cap=15, outage_ttl_s=60)
    one_ip = await asyncio.gather(*(store.acquire("1.1.1.1") for _ in range(60)))
    assert sum(r.allowed for r in one_ip) == 10
    many_ips = await asyncio.gather(*(store.acquire(f"10.0.0.{i}") for i in range(60)))
    assert sum(r.allowed for r in many_ips) == 5  # 10 already spent of the global 15


async def test_counters_expire():
    _, http, _, redis = make()
    await chat(http)
    keys = [k async for k in redis.scan_iter(match="demo:*")]
    assert len(keys) == 2
    for key in keys:
        assert 0 < await redis.ttl(key) <= 2 * 86400


async def test_forwarded_for_is_ignored_unless_proxies_are_trusted():
    _, http, _, _ = make(demo_ip_daily_limit=1)  # hops = 0
    await chat(http, ip="1.1.1.1")
    assert (await chat(http, ip="2.2.2.2"))["reason"] == "ip"  # spoofing didn't help


async def test_only_the_address_added_by_the_trusted_proxy_counts():
    _, http, _, _ = make(demo_ip_daily_limit=1, demo_trusted_proxy_hops=1)
    await chat(http, ip="6.6.6.6, 5.5.5.5")  # left entry is client-supplied
    assert (await chat(http, ip="7.7.7.7, 5.5.5.5"))["reason"] == "ip"


# ---- failure handling ----


async def test_counter_outage_serves_examples_without_calling_providers():
    _, http, providers, _ = make(store_cls=BrokenStore)
    d = await chat(http)
    assert d["source"] == "example" and d["reason"] == "unavailable"
    assert providers["groq"].calls == 0


async def test_all_providers_failing_is_a_friendly_response():
    _, http, providers, _ = make()
    providers["groq"].down = providers["gemini"].down = True
    d = await chat(http)
    assert d["source"] == "example" and d["reason"] == "providers_down"
    assert d["answer"] == find_example(CAPITAL).answer


async def test_malformed_requests_are_400():
    _, http, _, _ = make()
    for body in (
        {"prompt": ""},
        {"prompt": "   "},
        {"prompt": "x" * 501},
        {"prompt": "hi", "session_id": "short"},
        {},
    ):
        assert (await http.post("/demo/chat", json=body)).status_code == 400
    r = await http.post("/demo/outage", json={"session_id": "bad id!", "enabled": True})
    assert r.status_code == 400


# ---- simulated outage ----


async def test_outage_fails_over_for_that_session_only():
    _, http, providers, _ = make()
    assert await outage(http, True) == {"enabled": True, "expires_in_s": 300, "notice": None}

    down = await chat(http, session=SESSION)
    assert down["provider"] == "gemini" and down["answer"] == "from gemini"
    assert down["failed_over_from"] == "groq" and down["outage"] is True

    for other in (await chat(http, session="someone-elses-id"), await chat(http)):
        assert other["provider"] == "groq" and other["failed_over_from"] is None
        assert other["outage"] is False
    assert providers["groq"].calls == 2  # the pretend outage never touched the real provider


async def test_outage_does_not_trip_the_real_circuit_breaker():
    app, http, _, _ = make(breaker_failure_threshold=2)
    await outage(http, True)
    for _ in range(5):
        await chat(http, session=SESSION)
    assert app.state.router.breaker.state("groq").value == "closed"
    assert (await chat(http))["provider"] == "groq"


async def test_outage_can_be_switched_off_and_expires_on_its_own():
    _, http, _, redis = make(demo_outage_ttl_s=120)
    await outage(http, True)
    assert 0 < await redis.ttl(f"demo:outage:{SESSION}") <= 120
    assert await outage(http, False) == {"enabled": False, "expires_in_s": None, "notice": None}
    assert (await chat(http, session=SESSION))["provider"] == "groq"


async def test_outage_with_nowhere_to_fail_over_to_is_friendly():
    _, http, _, _ = make(chain=[Target("groq", "openai/gpt-oss-20b")])
    await outage(http, True)
    d = await chat(http, session=SESSION)
    assert d["source"] == "example" and d["reason"] == "providers_down"


async def test_outage_does_not_hide_a_cache_hit():
    _, http, _, _ = make(cache=True)
    await chat(http)
    await outage(http, True)
    d = await chat(http, session=SESSION)  # same prompt: answered before any provider is asked
    assert d["cache"] == "hit" and d["provider"] == "groq" and d["outage"] is True
    miss = await chat(http, "Why is the sky blue?", session=SESSION)
    assert miss["provider"] == "gemini" and miss["failed_over_from"] == "groq"


async def test_outage_toggle_and_lookup_survive_a_broken_store():
    _, http, _, _ = make(store_cls=BrokenStore)
    d = await outage(http, True)
    assert d["enabled"] is False and "Try again" in d["notice"]


# ---- misc ----


async def test_examples_endpoint_lists_the_saved_prompts():
    _, http, _, _ = make()
    r = await http.get("/demo/examples")
    assert r.json() == {"examples": [e.prompt for e in EXAMPLES]}


def test_example_lookup_ignores_case_spacing_and_end_punctuation():
    assert find_example("  what is the CAPITAL of  france ").answer.startswith("The capital")
    assert find_example("What is the capital of Spain?") is None


async def test_demo_outcomes_are_counted():
    _, http, _, _ = make(demo_ip_daily_limit=1)
    await chat(http)
    await chat(http)
    await chat(http, "Something else")
    text = (await http.get("/metrics")).text
    assert 'gateway_demo_requests_total{outcome="live"} 1.0' in text
    assert 'gateway_demo_requests_total{outcome="example"} 1.0' in text
    assert 'gateway_demo_requests_total{outcome="none"} 1.0' in text
