import asyncio
from datetime import UTC, datetime, timedelta

import fakeredis
import httpx
import numpy as np

from app.cache.embedder import Embedder
from app.cache.semantic import SemanticCache
from app.config import Settings
from app.demo.examples import EXAMPLES, find_example
from app.demo.store import DemoEvent, DemoStore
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
    defaults = {"backoff_base_s": 0, "backoff_max_s": 0, "demo_stats_cache_s": 0}
    settings = Settings(**{**defaults, **settings})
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
    keys = [k async for k in redis.scan_iter(match="demo:*") if b"demo:stats:" not in k]
    assert len(keys) == 2  # the per-IP and the global counter (stats keys have their own TTL)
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
    assert d["outage"] is True  # the page switches its toggle off when this is False


async def test_degraded_answers_report_whether_the_outage_is_on():
    _, http, _, _ = make(demo_ip_daily_limit=0)
    await outage(http, True)
    d = await chat(http, session=SESSION)
    assert d["reason"] == "ip" and d["outage"] is True
    assert (await chat(http, session="someone-elses-id"))["outage"] is False
    await outage(http, False)
    assert (await chat(http, session=SESSION))["outage"] is False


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


# ---- dashboard stats (GET /demo/stats) ----


async def stats(http, range_="24h"):
    r = await http.get("/demo/stats", params={"range": range_})
    assert r.status_code == 200, r.text
    return r.json()


async def test_stats_start_empty_with_a_full_set_of_buckets():
    _, http, _, _ = make()
    d = await stats(http)
    assert (d["range"], d["bucket"], len(d["buckets"])) == ("24h", "hour", 24)
    assert d["totals"]["requests"] == 0 and d["totals"]["cache_hit_rate"] is None
    assert d["providers"] == [] and d["notional"] is True
    week = await stats(http, "7d")
    assert (week["bucket"], len(week["buckets"])) == ("day", 7)


async def test_stats_count_live_cache_hits_spend_and_providers():
    _, http, _, _ = make(cache=True)
    await chat(http)  # miss -> groq
    await chat(http)  # exact repeat -> hit
    await chat(http, "Capital of France?")  # paraphrase -> hit
    await chat(http, "Why is the sky blue?")  # miss -> groq
    d = await stats(http)
    t = d["totals"]
    assert (t["requests"], t["live"], t["cached"], t["degraded"]) == (4, 2, 2, 0)
    assert t["cache_hit_rate"] == 0.5 and t["fallbacks"] == 0 and t["cost_usd"] > 0
    assert d["buckets"][-1]["requests"] == 4  # all in the current hour
    by_name = {p["provider"]: p for p in d["providers"]}
    assert by_name["groq"]["requests"] == 2 and by_name["groq"]["cost_usd"] == t["cost_usd"]
    assert by_name["cache"]["requests"] == 2 and by_name["cache"]["cost_usd"] == 0
    assert (await stats(http, "7d"))["totals"]["requests"] == 4


async def test_real_and_simulated_failovers_are_counted_apart():
    _, http, providers, _ = make()
    await outage(http, True)
    await chat(http, session=SESSION)  # pretend outage: groq "fails", gemini answers
    await outage(http, False)
    providers["groq"].down = True
    await chat(http, session=SESSION)  # the real groq is down
    t = (await stats(http))["totals"]
    assert (t["fallbacks"], t["simulated_fallbacks"]) == (1, 1)
    assert {p["provider"] for p in (await stats(http))["providers"]} == {"gemini"}


async def test_degraded_answers_are_counted_and_have_no_provider():
    _, http, _, _ = make(demo_ip_daily_limit=1)
    await chat(http)
    await chat(http)  # over the limit -> saved example
    await chat(http, "Something else")  # over the limit, no saved answer
    t = (await stats(http))["totals"]
    assert (t["requests"], t["live"], t["degraded"]) == (3, 1, 2)


async def test_a_failing_stats_write_never_reaches_the_visitor():
    class NoRecord(DemoStore):
        async def record(self, event, now=None):
            raise ConnectionError("redis is down")

    _, http, _, _ = make(store_cls=NoRecord)
    assert (await chat(http))["source"] == "live"


async def test_stats_read_failure_is_a_503_in_the_error_envelope():
    class NoStats(DemoStore):
        async def stats(self, buckets, bucket_hours, now=None):
            raise ConnectionError("redis is down")

    _, http, _, _ = make(store_cls=NoStats)
    r = await http.get("/demo/stats")
    assert r.status_code == 503 and r.json()["error"]["code"] == "stats_unavailable"


async def test_stats_answers_are_reused_for_the_cache_window():
    _, http, _, _ = make(demo_stats_cache_s=60)
    assert (await stats(http))["totals"]["requests"] == 0
    await chat(http)
    assert (await stats(http))["totals"]["requests"] == 0  # still the remembered answer
    assert (await stats(http, "7d"))["totals"]["requests"] == 1  # each range has its own


async def test_stats_rejects_an_unknown_range():
    _, http, _, _ = make()
    assert (await http.get("/demo/stats", params={"range": "1y"})).status_code == 400


async def test_store_buckets_by_hour_and_by_utc_day():
    _, _, _, redis = make()
    store = DemoStore(redis, 10, 200, 300)
    now = datetime(2026, 11, 11, 10, 30, tzinfo=UTC)
    live = DemoEvent("live", "groq", "miss", tokens=100, cost_usd=0.000005)
    await store.record(live, now=now)
    await store.record(live, now=now.replace(minute=5))  # same hour
    await store.record(live, now=now - timedelta(hours=1))
    await store.record(live, now=now - timedelta(days=1))  # yesterday, same hour
    await store.record(live, now=now - timedelta(days=9))  # too old for any view

    hourly = (await store.stats(24, 1, now=now)).buckets
    assert [b.requests for b in hourly[-3:]] == [0, 1, 2]
    assert hourly[-1].start == datetime(2026, 11, 11, 10, tzinfo=UTC)
    assert sum(b.requests for b in hourly) == 3  # yesterday's 10:30 is before the first bucket

    daily = await store.stats(7, 24, now=now)
    assert [b.requests for b in daily.buckets] == [0, 0, 0, 0, 0, 1, 3]
    assert daily.buckets[-1].tokens == 300 and daily.buckets[-1].cost_usd == 0.000015
    assert (daily.providers[0].provider, daily.providers[0].requests) == ("groq", 4)
    assert daily.providers[0].tokens == 400


async def test_stats_keys_expire_and_hold_only_counters():
    _, _, _, redis = make()
    store = DemoStore(redis, 10, 200, 300)
    await store.record(DemoEvent("live", "groq", "miss", tokens=5, cost_usd=0.1))
    (key,) = [k async for k in redis.scan_iter("demo:stats:*")]
    assert 0 < await redis.ttl(key) <= 8 * 86400
    allowed = {"req", "live", "cache_miss", "p:groq", "t:groq", "c:groq"}
    for field in await redis.hkeys(key):
        assert field.decode().split(":", 1)[1] in allowed
