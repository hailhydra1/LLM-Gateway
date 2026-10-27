"""Prometheus metrics, kept in a per-app registry so tests can build many apps without clashes."""

from collections.abc import Iterable

from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily

from app.routing.circuit_breaker import BreakerState, CircuitBreaker

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.3, 0.35, 0.4, 0.5, 1, 2.5, 5, 10, 30, 60)


class _BreakerCollector:
    """Reads breaker state at scrape time, so it is never stale and costs nothing per request."""

    def __init__(self, breaker: CircuitBreaker, providers: Iterable[str]):
        self._breaker = breaker
        self._providers = list(providers)

    def collect(self):
        family = GaugeMetricFamily(
            "gateway_circuit_breaker_state",
            "1 for the provider's current breaker state, 0 for the others.",
            labels=["provider", "state"],
        )
        for provider in self._providers:
            current = self._breaker.state(provider)
            for state in BreakerState:
                family.add_metric([provider, state.value], 1.0 if state is current else 0.0)
        yield family


class _CacheRatioCollector:
    def __init__(self, metrics: "Metrics"):
        self._metrics = metrics

    def collect(self):
        total = self._metrics.cache_hits + self._metrics.cache_misses
        family = GaugeMetricFamily(
            "gateway_cache_hit_ratio",
            "Cache hits / lookups since process start (absent until the first lookup).",
        )
        if total:
            family.add_metric([], self._metrics.cache_hits / total)
            yield family


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.cache_hits = 0
        self.cache_misses = 0
        self._requests = Counter(
            "gateway_requests_total",
            "Chat completion requests by answering provider ('cache' for hits, 'none' if no "
            "provider answered) and HTTP status.",
            ["provider", "status"],
            registry=self.registry,
        )
        self._duration = Histogram(
            "gateway_request_duration_seconds",
            "Chat completion latency, request arrival to last byte sent.",
            ["provider"],
            buckets=LATENCY_BUCKETS,
            registry=self.registry,
        )
        self._fallbacks = Counter(
            "gateway_fallbacks_total",
            "Times a request moved on to the next provider after a retryable failure.",
            ["from_provider", "to_provider"],
            registry=self.registry,
        )
        self._cache_lookups = Counter(
            "gateway_cache_lookups_total",
            "Semantic cache lookups by result.",
            ["result"],
            registry=self.registry,
        )
        self._demo_requests = Counter(
            "gateway_demo_requests_total",
            "Public demo chat requests by outcome: 'live' (a provider answered), 'cache' (answered "
            "from the cache), 'example' (saved answer served), 'none' (no answer to show).",
            ["outcome"],
            registry=self.registry,
        )
        self.registry.register(_CacheRatioCollector(self))

    def register_breaker(self, breaker: CircuitBreaker, providers: Iterable[str]) -> None:
        self.registry.register(_BreakerCollector(breaker, providers))

    def observe_request(self, provider: str, status: int, seconds: float) -> None:
        self._requests.labels(provider, str(status)).inc()
        self._duration.labels(provider).observe(seconds)

    def fallback(self, from_provider: str, to_provider: str) -> None:
        self._fallbacks.labels(from_provider, to_provider).inc()

    def demo_request(self, outcome: str) -> None:
        self._demo_requests.labels(outcome).inc()

    def cache_lookup(self, hit: bool) -> None:
        if hit:
            self.cache_hits += 1
        else:
            self.cache_misses += 1
        self._cache_lookups.labels("hit" if hit else "miss").inc()
