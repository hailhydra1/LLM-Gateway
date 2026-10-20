from datetime import UTC, datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


class ApiKey(Base):
    """Only the SHA-256 of a key is stored; the plaintext is shown once at creation."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(16))  # first chars, so humans can tell keys apart
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class RequestLog(Base):
    """One row per authenticated call to /v1/chat/completions, whatever its outcome."""

    __tablename__ = "requests"

    # BigInteger on Postgres; SQLite only auto-increments plain INTEGER primary keys.
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id"), index=True)
    alias: Mapped[str | None] = mapped_column(String(100))  # what the client asked for
    provider: Mapped[str | None] = mapped_column(String(50))  # who answered (null on failure)
    model: Mapped[str | None] = mapped_column(String(100))  # concrete provider model
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Numeric(12, 8), default=None)
    latency_ms: Mapped[int] = mapped_column(Integer)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[int] = mapped_column(Integer)  # HTTP status; 499 = client went away
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
