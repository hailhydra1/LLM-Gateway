from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.db.models import Base


def normalise_database_url(database_url: str) -> str:
    """Accept the URL as hosts hand it out (`postgresql://...?sslmode=require`). SQLAlchemy
    needs the async driver named, and asyncpg calls the TLS option `ssl` and has no
    `channel_binding` option."""
    url = make_url(database_url)
    if url.drivername not in ("postgres", "postgresql", "postgresql+asyncpg"):
        return database_url
    query = dict(url.query)
    query.pop("channel_binding", None)
    sslmode = query.pop("sslmode", None)
    if sslmode is not None:
        query["ssl"] = sslmode
    url = url.set(drivername="postgresql+asyncpg", query=query)
    return url.render_as_string(hide_password=False)


def make_session_factory(database_url: str) -> async_sessionmaker:
    # Engines connect lazily, so building one never needs a reachable database.
    # pool_pre_ping: a hosted database that sleeps when idle (Neon) closes open connections,
    # so test each pooled one before use and replace it if it is dead.
    engine = create_async_engine(normalise_database_url(database_url), pool_pre_ping=True)
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
