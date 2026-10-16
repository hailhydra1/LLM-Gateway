"""Per-provider circuit breaker.

closed --N consecutive failures--> open --recovery timeout--> half-open
half-open --probe succeeds--> closed;  half-open --probe fails--> open

State lives behind the `CircuitBreaker` interface so a Redis-backed version can replace the
in-memory one for multi-instance deployments without touching the router.
"""

import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker(ABC):
    @abstractmethod
    def allow(self, provider: str) -> bool:
        """May a call go to this provider now? In half-open, a True reserves a probe slot,
        which must be returned via record_success / record_failure / release."""

    @abstractmethod
    def record_success(self, provider: str) -> None: ...

    @abstractmethod
    def record_failure(self, provider: str) -> None: ...

    @abstractmethod
    def release(self, provider: str) -> None:
        """The call ended with no verdict (cancelled / crashed): free any probe slot."""

    @abstractmethod
    def state(self, provider: str) -> BreakerState: ...


@dataclass
class _Entry:
    state: BreakerState = BreakerState.CLOSED
    failures: int = 0  # consecutive, only meaningful while closed
    opened_at: float = 0.0
    probes: int = 0  # half-open calls currently in flight


class InMemoryCircuitBreaker(CircuitBreaker):
    """Single-process state. Not shared across instances; no locks needed because every
    method is synchronous and runs to completion on the event loop."""

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout_s: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._threshold = failure_threshold
        self._recovery = recovery_timeout_s
        self._half_open_max = half_open_max_calls
        self._clock = clock
        self._entries: dict[str, _Entry] = {}

    def _entry(self, provider: str) -> _Entry:
        e = self._entries.setdefault(provider, _Entry())
        if e.state is BreakerState.OPEN and self._clock() - e.opened_at >= self._recovery:
            e.state, e.probes = BreakerState.HALF_OPEN, 0
        return e

    def state(self, provider: str) -> BreakerState:
        return self._entry(provider).state

    def allow(self, provider: str) -> bool:
        e = self._entry(provider)
        if e.state is BreakerState.CLOSED:
            return True
        if e.state is BreakerState.HALF_OPEN and e.probes < self._half_open_max:
            e.probes += 1
            return True
        return False

    def record_success(self, provider: str) -> None:
        e = self._entry(provider)
        if e.state is not BreakerState.OPEN:  # a stale success must not close an open breaker
            self._entries[provider] = _Entry()  # closed, counters reset

    def record_failure(self, provider: str) -> None:
        e = self._entry(provider)
        if e.state is BreakerState.HALF_OPEN:
            self._trip(e)
        elif e.state is BreakerState.CLOSED:
            e.failures += 1
            if e.failures >= self._threshold:
                self._trip(e)
        # Already open: a late failure from a call started before the trip changes nothing.

    def release(self, provider: str) -> None:
        e = self._entry(provider)
        if e.state is BreakerState.HALF_OPEN and e.probes > 0:
            e.probes -= 1

    def _trip(self, e: _Entry) -> None:
        e.state, e.opened_at, e.failures, e.probes = BreakerState.OPEN, self._clock(), 0, 0
