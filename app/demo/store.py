"""Public-demo state in Redis: daily quotas (per IP and global) and per-session fake outages."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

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
_STATS_TTL_S = 8 * 86400  # the dashboard shows at most 7 days
_NANO = 1_000_000_000  # costs are kept as integer nano-dollars so HINCRBY can add them up


@dataclass(frozen=True)
class DemoEvent:
    """What one admitted /demo/chat request amounted to, for the dashboard counters."""

    source: str  # "live" | "example" | "none"
    provider: str | None = None  # who answered; "cache" is used for a cache hit
    cache: str | None = None  # "hit" | "miss" | None (not eligible / cache failed)
    tokens: int = 0
    cost_usd: float = 0.0
    failed_over: bool = False  # a later provider answered because an earlier one failed
    simulated: bool = False  # the visitor's pretend outage was on


@dataclass(frozen=True)
class StatsBucket:
    start: datetime  # UTC start of the hour (or day)
    requests: int = 0
    live: int = 0  # a provider answered
    cached: int = 0  # the semantic cache answered
    degraded: int = 0  # saved example or nothing (limits used up, providers down)
    cache_hits: int = 0
    cache_misses: int = 0
    fallbacks: int = 0  # real failovers
    simulated_fallbacks: int = 0  # failovers caused by a visitor's pretend outage
    tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class ProviderStats:
    provider: str
    requests: int
    tokens: int
    cost_usd: float


@dataclass(frozen=True)
class Stats:
    buckets: list[StatsBucket]
    providers: list[ProviderStats]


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

    async def record(self, event: DemoEvent, now: datetime | None = None) -> None:
        """Add one request to the hourly counters: Redis hash `demo:stats:<YYYYMMDD>`, one set of
        fields per hour (`<HH>:req`, `<HH>:live`, `<HH>:p:<provider>`, ...). Only counts: no
        prompt, answer, IP or session is stored."""
        now = now or datetime.now(UTC)
        key, hh = f"demo:stats:{now:%Y%m%d}", f"{now:%H}"
        counts: dict[str, int] = {"req": 1}
        if event.source != "live":
            counts["degraded"] = 1
        elif event.cache == "hit":
            counts["cached"] = 1
        else:
            counts["live"] = 1
        if event.cache in ("hit", "miss"):
            counts[f"cache_{event.cache}"] = 1
        if event.failed_over and event.cache != "hit":  # a hit never called a provider
            counts["fb_sim" if event.simulated else "fb"] = 1
        if event.source == "live" and event.provider:
            p = event.provider if event.cache != "hit" else "cache"
            counts[f"p:{p}"] = 1
            counts[f"t:{p}"] = event.tokens
            counts[f"c:{p}"] = round(event.cost_usd * _NANO)
        async with self._redis.pipeline(transaction=False) as pipe:
            for name, n in counts.items():
                if n:
                    pipe.hincrby(key, f"{hh}:{name}", n)
            pipe.expire(key, _STATS_TTL_S)
            await pipe.execute()

    async def stats(self, buckets: int, bucket_hours: int, now: datetime | None = None) -> Stats:
        """The last `buckets` buckets of `bucket_hours` hours (1 = hourly, 24 = whole UTC days),
        oldest first, the last one holding the current hour/day. Empty buckets are included."""
        now = now or datetime.now(UTC)
        if bucket_hours == 24:
            last = now.replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            last = now.replace(minute=0, second=0, microsecond=0)
        step = timedelta(hours=bucket_hours)
        starts = [last - step * i for i in range(buckets - 1, -1, -1)]
        first_day = starts[0].replace(hour=0)
        days = [first_day + timedelta(days=i) for i in range((last - first_day).days + 1)]
        async with self._redis.pipeline(transaction=False) as pipe:
            for d in days:
                pipe.hgetall(f"demo:stats:{d:%Y%m%d}")
            raw = await pipe.execute()

        # (day, hour) -> {counter name: value}
        by_hour: dict[tuple[str, int], dict[str, int]] = {}
        for d, fields in zip(days, raw, strict=True):
            for field, value in fields.items():
                hh, name = (field.decode() if isinstance(field, bytes) else field).split(":", 1)
                by_hour.setdefault((f"{d:%Y%m%d}", int(hh)), {})[name] = int(value)

        out: list[StatsBucket] = []
        providers: dict[str, list[float]] = {}
        for start in starts:
            c: dict[str, int] = {}
            for h in range(bucket_hours):
                t = start + timedelta(hours=h)
                for name, value in by_hour.get((f"{t:%Y%m%d}", t.hour), {}).items():
                    c[name] = c.get(name, 0) + value
            for name, value in c.items():
                if name.startswith("p:"):
                    p = providers.setdefault(name[2:], [0, 0, 0])
                    p[0] += value
                elif name.startswith("t:"):
                    providers.setdefault(name[2:], [0, 0, 0])[1] += value
                elif name.startswith("c:"):
                    providers.setdefault(name[2:], [0, 0, 0])[2] += value
            out.append(
                StatsBucket(
                    start=start,
                    requests=c.get("req", 0),
                    live=c.get("live", 0),
                    cached=c.get("cached", 0),
                    degraded=c.get("degraded", 0),
                    cache_hits=c.get("cache_hit", 0),
                    cache_misses=c.get("cache_miss", 0),
                    fallbacks=c.get("fb", 0),
                    simulated_fallbacks=c.get("fb_sim", 0),
                    tokens=sum(v for n, v in c.items() if n.startswith("t:")),
                    cost_usd=sum(v for n, v in c.items() if n.startswith("c:")) / _NANO,
                )
            )
        return Stats(
            buckets=out,
            providers=sorted(
                (
                    ProviderStats(name, int(r), int(t), cost / _NANO)
                    for name, (r, t, cost) in providers.items()
                ),
                key=lambda p: -p.requests,
            ),
        )

    @property
    def outage_ttl_s(self) -> int:
        return self._outage_ttl_s
