import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.auth.keys import hash_key
from app.db.models import ApiKey
from app.db.session import create_tables


@dataclass(frozen=True)
class KeyRecord:
    id: int
    name: str
    prefix: str
    created_at: datetime


class KeyStore(ABC):
    async def init(self) -> None:  # noqa: B027 - optional hook
        """Prepare storage (create tables). Called once at app startup."""

    @abstractmethod
    async def add(self, name: str, key: str) -> KeyRecord:
        """Persist a key (stored hashed) and return its record."""

    @abstractmethod
    async def lookup(self, key: str) -> KeyRecord | None:
        """The record for an active key, or None if unknown or revoked."""


class SqlKeyStore(KeyStore):
    def __init__(self, session_factory: async_sessionmaker):
        self._sessions = session_factory

    async def init(self) -> None:
        await create_tables(self._sessions.kw["bind"])

    async def add(self, name: str, key: str) -> KeyRecord:
        row = ApiKey(name=name, key_hash=hash_key(key), prefix=key[:7])
        async with self._sessions() as s:
            s.add(row)
            await s.commit()
        return _record(row)

    async def lookup(self, key: str) -> KeyRecord | None:
        async with self._sessions() as s:
            row = await s.scalar(
                select(ApiKey).where(ApiKey.key_hash == hash_key(key), ApiKey.revoked_at.is_(None))
            )
        return _record(row) if row else None


class CachingKeyStore(KeyStore):
    """Remembers successful lookups for `ttl_s` seconds so most requests skip the database.

    Only found keys are cached: an unknown key is looked up every time (so a key created a
    moment ago works immediately), and a revoked key stops working at most `ttl_s` after the
    revocation. Concurrent lookups of a key that is not cached share one database call.
    Per-process memory; bounded by `max_entries` (cleared when full).
    """

    def __init__(
        self,
        inner: KeyStore,
        ttl_s: float = 30.0,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._inner = inner
        self._ttl = ttl_s
        self._max = max_entries
        self._clock = clock
        self._cache: dict[str, tuple[float, KeyRecord]] = {}  # key hash -> (expires_at, record)
        self._inflight: dict[str, asyncio.Future[KeyRecord | None]] = {}

    async def init(self) -> None:
        await self._inner.init()

    async def add(self, name: str, key: str) -> KeyRecord:
        return await self._inner.add(name, key)

    async def lookup(self, key: str) -> KeyRecord | None:
        h = hash_key(key)
        hit = self._cache.get(h)
        if hit and hit[0] > self._clock():
            return hit[1]
        pending = self._inflight.get(h)
        if pending is not None:
            return await asyncio.shield(pending)
        future = self._inflight[h] = asyncio.get_running_loop().create_future()
        try:
            record = await self._inner.lookup(key)
        except BaseException as e:
            future.set_exception(e)
            future.exception()  # mark retrieved: nobody may be waiting
            raise
        else:
            if record is not None:
                if len(self._cache) >= self._max:
                    self._cache.clear()
                self._cache[h] = (self._clock() + self._ttl, record)
            future.set_result(record)
            return record
        finally:
            del self._inflight[h]


class InMemoryKeyStore(KeyStore):
    """For tests and local experiments; keys vanish on restart."""

    def __init__(self, keys: tuple[str, ...] = ()):
        self._rows: dict[str, KeyRecord] = {}
        for i, key in enumerate(keys, 1):
            self._rows[hash_key(key)] = KeyRecord(i, f"key{i}", key[:7], datetime.now(UTC))

    async def add(self, name: str, key: str) -> KeyRecord:
        rec = KeyRecord(len(self._rows) + 1, name, key[:7], datetime.now(UTC))
        self._rows[hash_key(key)] = rec
        return rec

    async def lookup(self, key: str) -> KeyRecord | None:
        return self._rows.get(hash_key(key))


def _record(row: ApiKey) -> KeyRecord:
    return KeyRecord(row.id, row.name, row.prefix, row.created_at)
