from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import RequestLog
from app.db.session import create_tables


@dataclass
class RequestEntry:
    key_id: int
    status: int
    latency_ms: int
    alias: str | None = None
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None
    cache_hit: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class UsageRow:
    """Answered requests of one key on one UTC day through one provider."""

    day: date
    provider: str
    requests: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class RequestLogStore(ABC):
    async def init(self) -> None:  # noqa: B027 - optional hook
        """Prepare storage (create tables). Called once at app startup."""

    @abstractmethod
    async def add_many(self, entries: list[RequestEntry]) -> None:
        """Persist a batch of entries."""

    @abstractmethod
    async def usage(self, key_id: int, start: datetime, end: datetime) -> list[UsageRow]:
        """Per-day, per-provider totals for rows with start <= created_at < end that a provider
        answered (failures have no provider and no cost). Ordered by day, then provider."""


class SqlRequestLogStore(RequestLogStore):
    def __init__(self, session_factory: async_sessionmaker):
        self._sessions = session_factory

    async def init(self) -> None:
        await create_tables(self._sessions.kw["bind"])

    async def add_many(self, entries: list[RequestEntry]) -> None:
        async with self._sessions() as s:
            s.add_all(RequestLog(**vars(e)) for e in entries)
            await s.commit()

    async def usage(self, key_id: int, start: datetime, end: datetime) -> list[UsageRow]:
        day = func.date(RequestLog.created_at)  # UTC day; Postgres uses the session time zone
        query = (
            select(
                day,
                RequestLog.provider,
                func.count(),
                func.sum(RequestLog.prompt_tokens),
                func.sum(RequestLog.completion_tokens),
                func.coalesce(func.sum(RequestLog.cost_usd), 0),
            )
            .where(
                RequestLog.key_id == key_id,
                RequestLog.provider.is_not(None),
                RequestLog.created_at >= start,
                RequestLog.created_at < end,
            )
            .group_by(day, RequestLog.provider)
            .order_by(day, RequestLog.provider)
        )
        async with self._sessions() as s:
            result = await s.execute(query)
        return [
            UsageRow(date.fromisoformat(str(d)), p, n, int(pt), int(ct), float(c))
            for d, p, n, pt, ct, c in result
        ]


class InMemoryRequestLogStore(RequestLogStore):
    """For tests: rows stay in `.rows`."""

    def __init__(self) -> None:
        self.rows: list[RequestEntry] = []

    async def add_many(self, entries: list[RequestEntry]) -> None:
        self.rows.extend(entries)

    async def usage(self, key_id: int, start: datetime, end: datetime) -> list[UsageRow]:
        totals: dict[tuple[date, str], list[float]] = {}
        for r in self.rows:
            if r.key_id != key_id or r.provider is None or not start <= r.created_at < end:
                continue
            t = totals.setdefault((r.created_at.astimezone(UTC).date(), r.provider), [0, 0, 0, 0.0])
            t[0] += 1
            t[1] += r.prompt_tokens
            t[2] += r.completion_tokens
            t[3] += r.cost_usd or 0.0
        return [
            UsageRow(d, p, int(n), int(pt), int(ct), c)
            for (d, p), (n, pt, ct, c) in sorted(totals.items())
        ]
