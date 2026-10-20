import asyncio
import time

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.store import InMemoryKeyStore
from app.config import Settings
from app.db.models import RequestLog
from app.main import create_app
from app.providers.mock import MockProvider
from app.requestlog.store import (
    InMemoryRequestLogStore,
    RequestEntry,
    RequestLogStore,
    SqlRequestLogStore,
)
from app.requestlog.writer import AsyncRequestLogger
from app.routing.aliases import Target
from tests.test_streaming import DiesMidStream

BODY = {"model": "mock", "messages": [{"role": "user", "content": "hi"}]}
AUTH = {"authorization": "Bearer test-key"}


def make(providers=None, aliases=None, store=None, **settings):
    app = create_app(
        Settings(backoff_base_s=0, **settings),
        providers=providers or {"mock": MockProvider(reply="one two three")},
        aliases=aliases,
        request_log_store=store,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return app, http


async def rows(app) -> list[RequestEntry]:
    await app.state.request_logger.flush()
    return app.state.request_log_store.rows


async def test_successful_request_is_logged_with_details():
    app, http = make()
    r = await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    (row,) = await rows(app)
    usage = r.json()["usage"]
    assert row.key_id == 1
    assert (row.alias, row.provider, row.model) == ("mock", "mock", "mock-model")
    assert row.status == 200
    assert row.prompt_tokens == usage["prompt_tokens"] == 1
    assert row.completion_tokens == usage["completion_tokens"] == 3
    assert row.cache_hit is False
    assert row.latency_ms >= 0


async def test_latency_covers_the_provider_call():
    app, http = make(providers={"mock": MockProvider(latency_s=0.05)})
    await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    (row,) = await rows(app)
    assert row.latency_ms >= 45


async def test_unknown_alias_is_logged():
    app, http = make()
    await http.post("/v1/chat/completions", json={**BODY, "model": "nope"}, headers=AUTH)
    (row,) = await rows(app)
    assert (row.status, row.alias, row.provider) == (404, "nope", None)


async def test_invalid_body_is_logged():
    app, http = make()
    await http.post("/v1/chat/completions", json={"model": "mock"}, headers=AUTH)
    (row,) = await rows(app)
    assert row.status == 400 and row.alias is None


async def test_provider_failure_is_logged_as_failure():
    app, http = make(providers={"mock": MockProvider(failure_rate=1.0)})
    r = await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    (row,) = await rows(app)
    assert r.status_code == row.status == 502
    assert row.provider is None and row.prompt_tokens == 0


async def test_rate_limited_request_is_logged():
    app, http = make(rate_limit_rpm=1)
    await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    assert [r.status for r in await rows(app)] == [200, 429]


async def test_unauthenticated_requests_are_not_logged():
    app, http = make()
    await http.post("/v1/chat/completions", json=BODY)
    await http.post("/v1/chat/completions", json=BODY, headers={"authorization": "Bearer nope"})
    assert await rows(app) == []


async def test_only_chat_completions_is_logged():
    app, http = make()
    await http.get("/health")
    assert await rows(app) == []


async def test_stream_is_logged_when_it_finishes():
    app, http = make()
    r = await http.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=AUTH)
    assert r.status_code == 200
    (row,) = await rows(app)
    assert (row.status, row.provider, row.model) == (200, "mock", "mock-model")


async def test_stream_failing_midway_is_logged_as_failure():
    app, http = make(
        providers={"a": DiesMidStream("a", status=503)}, aliases={"fast": [Target("a", "a-m")]}
    )
    r = await http.post(
        "/v1/chat/completions", json={**BODY, "model": "fast", "stream": True}, headers=AUTH
    )
    assert r.status_code == 200  # headers were already sent
    (row,) = await rows(app)
    assert row.status == 502 and row.provider == "a"


class SlowStore(RequestLogStore):
    def __init__(self):
        self.rows: list[RequestEntry] = []

    async def add_many(self, entries):
        await asyncio.sleep(0.3)
        self.rows.extend(entries)

    async def usage(self, key_id, start, end):
        return []


async def test_slow_database_does_not_slow_requests():
    store = SlowStore()
    app, http = make(store=store)
    t = time.perf_counter()
    await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    assert time.perf_counter() - t < 0.2  # well under the store's 0.3 s
    assert store.rows == []  # not written yet...
    await app.state.request_logger.flush()
    assert len(store.rows) == 1  # ...but not lost


class BrokenStore(RequestLogStore):
    async def add_many(self, entries):
        raise RuntimeError("db down")

    async def usage(self, key_id, start, end):
        return []


async def test_broken_database_does_not_fail_requests():
    app, http = make(store=BrokenStore())
    for _ in range(2):
        r = await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
        assert r.status_code == 200
    await app.state.request_logger.flush()  # worker survived the errors and drained the queue


async def test_full_queue_drops_entries_instead_of_blocking():
    store = SlowStore()
    logger = AsyncRequestLogger(store, max_queue=2)
    for _ in range(10):
        logger.record(RequestEntry(key_id=1, status=200, latency_ms=1))  # never blocks
    await logger.close()
    assert 0 < len(store.rows) < 10


async def test_entries_are_batched():
    class Counting(InMemoryRequestLogStore):
        batches = 0

        async def add_many(self, entries):
            Counting.batches += 1
            await super().add_many(entries)

    store = Counting()
    logger = AsyncRequestLogger(store)
    for _ in range(20):
        logger.record(RequestEntry(key_id=1, status=200, latency_ms=1))
    await logger.flush()
    assert len(store.rows) == 20
    assert Counting.batches < 20


async def test_sql_store_round_trip(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'gw.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = SqlRequestLogStore(sessions)
    await store.init()
    app = create_app(
        Settings(),
        providers={"mock": MockProvider()},
        key_store=InMemoryKeyStore(("test-key",)),
        request_log_store=store,
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    await http.post("/v1/chat/completions", json=BODY, headers=AUTH)
    await http.post("/v1/chat/completions", json={"model": "mock"}, headers=AUTH)
    await app.state.request_logger.flush()
    async with sessions() as s:
        saved = (await s.scalars(select(RequestLog).order_by(RequestLog.id))).all()
    assert [r.status for r in saved] == [200, 400]
    assert saved[0].provider == "mock" and saved[0].created_at is not None
    await engine.dispose()
