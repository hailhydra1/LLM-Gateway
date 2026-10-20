from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.accounting.pricing import cost_usd
from app.auth.store import InMemoryKeyStore
from app.config import Settings
from app.db.models import RequestLog
from app.main import create_app
from app.providers.mock import MockProvider
from app.requestlog.store import InMemoryRequestLogStore, RequestEntry, SqlRequestLogStore
from app.routing.aliases import Target

AUTH = {"authorization": "Bearer test-key"}
BODY = {"model": "mock", "messages": [{"role": "user", "content": "hi"}]}
NOON = datetime(2026, 10, 18, 12, tzinfo=UTC)


def test_cost_uses_per_million_prices():
    # groq gpt-oss-20b: $0.075 in / $0.30 out per 1M tokens
    assert cost_usd("groq", "openai/gpt-oss-20b", 1_000_000, 1_000_000) == pytest.approx(0.375)
    assert cost_usd("groq", "openai/gpt-oss-20b", 1000, 0) == pytest.approx(0.000075)
    assert cost_usd("mock", "mock-model", 500, 500) == 0


def test_unknown_model_has_no_cost_rather_than_zero():
    assert cost_usd("groq", "some-new-model", 100, 100) is None


async def test_request_cost_is_logged():
    store = InMemoryRequestLogStore()
    app = create_app(
        Settings(),
        providers={"groq": MockProvider("groq", reply="a b c d")},
        aliases={"fast": [Target("groq", "openai/gpt-oss-20b")]},
        request_log_store=store,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    await http.post("/v1/chat/completions", json={**BODY, "model": "fast"}, headers=AUTH)
    await app.state.request_logger.flush()
    (row,) = store.rows
    assert row.cost_usd == pytest.approx((1 * 0.075 + 4 * 0.30) / 1e6)


def entry(day_offset=0, provider="groq", prompt=10, completion=20, cost=0.001, key_id=1, hour=12):
    when = (NOON + timedelta(days=day_offset)).replace(hour=hour)
    return RequestEntry(
        key_id=key_id,
        status=200,
        latency_ms=5,
        alias="fast",
        provider=provider,
        model="m",
        prompt_tokens=prompt,
        completion_tokens=completion,
        cost_usd=cost,
        created_at=when,
    )


ENTRIES = [
    entry(0, "groq", 10, 20, 0.001),
    entry(0, "groq", 5, 5, 0.002, hour=23),
    entry(0, "gemini", 100, 200, 0.05),
    entry(1, "groq", 1, 1, 0.003),
    entry(-5, "groq", 7, 7, 0.004),
    entry(0, None, 0, 0, None),  # failed request: no provider
    entry(0, "groq", 999, 999, 9.0, key_id=2),  # someone else's
]


async def make_sql(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'gw.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = SqlRequestLogStore(sessions)
    await store.init()
    await store.add_many(ENTRIES)
    return engine, sessions, store


def client(store):
    app = create_app(
        Settings(),
        providers={"mock": MockProvider()},
        key_store=InMemoryKeyStore(("test-key",)),
        request_log_store=store,
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")


async def test_usage_matches_the_sum_of_logged_rows(tmp_path):
    engine, sessions, store = await make_sql(tmp_path)
    http = client(store)
    r = await http.get("/v1/usage", params={"from": "2026-10-13", "to": "2026-10-19"}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()

    async with sessions() as s:
        mine = (
            await s.scalars(
                select(RequestLog).where(RequestLog.key_id == 1, RequestLog.provider.is_not(None))
            )
        ).all()
    assert body["totals"]["requests"] == len(mine) == 5
    assert body["totals"]["prompt_tokens"] == sum(r.prompt_tokens for r in mine)
    assert body["totals"]["completion_tokens"] == sum(r.completion_tokens for r in mine)
    assert body["totals"]["total_tokens"] == sum(
        r.prompt_tokens + r.completion_tokens for r in mine
    )
    assert body["totals"]["cost_usd"] == pytest.approx(sum(float(r.cost_usd) for r in mine))

    assert [(d["date"], d["provider"], d["requests"]) for d in body["data"]] == [
        ("2026-10-13", "groq", 1),
        ("2026-10-18", "gemini", 1),
        ("2026-10-18", "groq", 2),
        ("2026-10-19", "groq", 1),
    ]
    day = body["data"][2]
    assert day["total_tokens"] == 40 and day["cost_usd"] == pytest.approx(0.003)
    await engine.dispose()


async def test_date_range_is_inclusive_and_filters(tmp_path):
    engine, _, store = await make_sql(tmp_path)
    http = client(store)
    r = await http.get("/v1/usage", params={"from": "2026-10-18", "to": "2026-10-18"}, headers=AUTH)
    assert r.json()["totals"]["requests"] == 3  # both 12:00 and 23:00 rows count
    r = await http.get("/v1/usage", params={"from": "2026-01-01", "to": "2026-01-02"}, headers=AUTH)
    assert r.json()["data"] == [] and r.json()["totals"]["requests"] == 0
    await engine.dispose()


async def test_in_memory_store_agrees_with_sql_store(tmp_path):
    engine, _, sql = await make_sql(tmp_path)
    mem = InMemoryRequestLogStore()
    await mem.add_many(ENTRIES)
    start, end = datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 11, 1, tzinfo=UTC)
    a, b = await sql.usage(1, start, end), await mem.usage(1, start, end)
    assert [(r.day, r.provider, r.requests, r.prompt_tokens) for r in a] == [
        (r.day, r.provider, r.requests, r.prompt_tokens) for r in b
    ]
    await engine.dispose()


async def test_usage_end_to_end_counts_just_made_requests():
    store = InMemoryRequestLogStore()
    http = client(store)
    for _ in range(3):
        await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    r = await http.get("/v1/usage", headers=AUTH)  # no flush by the test: endpoint must see them
    totals = r.json()["totals"]
    assert totals["requests"] == 3
    assert r.json()["notional"] is True
    assert r.json()["data"][0]["provider"] == "mock"


async def test_usage_requires_a_key_and_validates_dates():
    http = client(InMemoryRequestLogStore())
    assert (await http.get("/v1/usage")).status_code == 401
    r = await http.get("/v1/usage", params={"from": "2026-10-19", "to": "2026-10-01"}, headers=AUTH)
    assert r.status_code == 400
    r = await http.get("/v1/usage", params={"from": "yesterday"}, headers=AUTH)
    assert r.status_code == 400
