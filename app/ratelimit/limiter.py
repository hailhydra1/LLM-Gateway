"""Per-key rate limiting: requests/minute (sliding window) and tokens/day, both in Redis."""

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis

WINDOW_S = 60

# One atomic step: check the token budget, drop expired entries, count what is left in the
# window, and either admit (ZADD) or report how long until a slot frees. Redis runs a script
# without interleaving other commands, so parallel requests can never both take the last slot.
# Time comes from Redis (TIME) so every gateway instance shares one clock.
_CHECK_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local token_limit = tonumber(ARGV[4])

local used = tonumber(redis.call('GET', KEYS[2]) or '0')
if token_limit > 0 and used >= token_limit then
  return {0, 'tokens', 0, used, 0}
end

redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now - window)
local count = redis.call('ZCARD', KEYS[1])
if count >= limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return {0, 'requests', tonumber(oldest[2]) + window - now, used, count}
end

redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
return {1, '', tonumber(oldest[2]) + window - now, used, count + 1}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    reason: str | None  # "requests" | "tokens" when denied
    limit_requests: int
    remaining_requests: int
    reset_requests_s: int  # seconds until a request slot frees up
    limit_tokens: int  # 0 = unlimited
    remaining_tokens: int
    reset_tokens_s: int  # seconds until the daily token budget resets (UTC midnight)

    @property
    def retry_after_s(self) -> int:
        return self.reset_tokens_s if self.reason == "tokens" else self.reset_requests_s


class RateLimiter(ABC):
    @abstractmethod
    async def check(self, key_id: int) -> RateLimitResult:
        """Admit or reject one request for this key (admitting consumes a request slot)."""

    @abstractmethod
    async def record_tokens(self, key_id: int, tokens: int) -> None:
        """Add tokens actually used by a finished request to today's total."""


class RedisRateLimiter(RateLimiter):
    def __init__(self, redis: Redis, requests_per_minute: int, tokens_per_day: int = 0):
        self._redis = redis
        self._rpm = requests_per_minute
        self._tpd = tokens_per_day
        self._script = redis.register_script(_CHECK_LUA)

    async def check(self, key_id: int) -> RateLimitResult:
        now = datetime.now(UTC)
        allowed, reason, wait_ms, used, in_window = await self._script(
            keys=[f"rl:rpm:{key_id}", self._tokens_key(key_id, now)],
            args=[WINDOW_S * 1000, self._rpm, uuid.uuid4().hex, self._tpd],
        )
        if isinstance(reason, bytes):
            reason = reason.decode()
        return RateLimitResult(
            allowed=bool(allowed),
            reason=reason or None,
            limit_requests=self._rpm,
            remaining_requests=max(0, self._rpm - int(in_window)),
            reset_requests_s=max(1, -(-int(wait_ms) // 1000)),  # ceil to whole seconds
            limit_tokens=self._tpd,
            remaining_tokens=max(0, self._tpd - int(used)) if self._tpd else 0,
            reset_tokens_s=_seconds_to_midnight(now),
        )

    async def record_tokens(self, key_id: int, tokens: int) -> None:
        if tokens <= 0:
            return
        key = self._tokens_key(key_id, datetime.now(UTC))
        pipe = self._redis.pipeline()
        pipe.incrby(key, tokens)
        pipe.expire(key, 2 * 86400)
        await pipe.execute()

    @staticmethod
    def _tokens_key(key_id: int, now: datetime) -> str:
        return f"rl:tpd:{key_id}:{now:%Y%m%d}"


def _seconds_to_midnight(now: datetime) -> int:
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((midnight - now).total_seconds()))


def build_redis(url: str) -> Redis:
    # Hosted Redis drops idle connections: ping one that has sat unused before reusing it, and
    # time out instead of hanging a request if the server stops answering.
    return Redis.from_url(
        url, health_check_interval=30, socket_connect_timeout=5, socket_timeout=5
    )
