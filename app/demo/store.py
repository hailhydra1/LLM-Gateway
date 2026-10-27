"""Public-demo state in Redis: daily quotas (per IP and global) and per-session fake outages."""

from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis

# Check both counters, then bump both, as one step: parallel requests can't both take the last
# slot, and a request refused by the global cap doesn't burn the visitor's own allowance.
_ACQUIRE_LUA = """
local ip = tonumber(redis.call('GET', KEYS[1]) or '0')
local total = tonumber(redis.call('GET', KEYS[2]) or '0')
if ip >= tonumber(ARGV[1]) then return {0, 'ip', ip, total} end
if total >= tonumber(ARGV[2]) then return {0, 'global', ip, total} end
ip = redis.call('INCR', KEYS[1])
total = redis.call('INCR', KEYS[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
redis.call('EXPIRE', KEYS[2], ARGV[3])
return {1, '', ip, total}
"""
_COUNTER_TTL_S = 2 * 86400


@dataclass(frozen=True)
class QuotaResult:
    allowed: bool
    reason: str | None  # "ip" | "global" when denied
    ip_limit: int
    ip_remaining: int


class DemoStore:
    def __init__(self, redis: Redis, ip_daily_limit: int, global_daily_cap: int, outage_ttl_s: int):
        self._redis = redis
        self._ip_limit = ip_daily_limit
        self._global_cap = global_daily_cap
        self._outage_ttl_s = outage_ttl_s
        self._script = redis.register_script(_ACQUIRE_LUA)

    async def acquire(self, ip: str) -> QuotaResult:
        """Admit or refuse one live demo request (admitting uses up one try; UTC-day counters)."""
        day = f"{datetime.now(UTC):%Y%m%d}"
        allowed, reason, ip_used, _ = await self._script(
            keys=[f"demo:ip:{ip}:{day}", f"demo:global:{day}"],
            args=[self._ip_limit, self._global_cap, _COUNTER_TTL_S],
        )
        if isinstance(reason, bytes):
            reason = reason.decode()
        return QuotaResult(
            allowed=bool(allowed),
            reason=reason or None,
            ip_limit=self._ip_limit,
            ip_remaining=max(0, self._ip_limit - int(ip_used)),
        )

    async def set_outage(self, session_id: str, enabled: bool) -> None:
        """Simulated outage for one visitor's session; it ends by itself after the TTL."""
        key = f"demo:outage:{session_id}"
        if enabled:
            await self._redis.set(key, "1", ex=self._outage_ttl_s)
        else:
            await self._redis.delete(key)

    async def outage_active(self, session_id: str) -> bool:
        return bool(await self._redis.exists(f"demo:outage:{session_id}"))

    @property
    def outage_ttl_s(self) -> int:
        return self._outage_ttl_s
