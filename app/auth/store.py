from abc import ABC, abstractmethod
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
