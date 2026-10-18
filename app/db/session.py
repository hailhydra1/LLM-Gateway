from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.db.models import Base


def make_session_factory(database_url: str) -> async_sessionmaker:
    # Engines connect lazily, so building one never needs a reachable database.
    return async_sessionmaker(create_async_engine(database_url), expire_on_commit=False)


async def create_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
