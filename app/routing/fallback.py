"""Ordered fallback across providers with per-provider timeouts and jittered backoff."""

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from app.providers.base import ChatChunk, ChatRequest, ChatResponse, Provider, ProviderError
from app.routing.aliases import Target
from app.routing.circuit_breaker import CircuitBreaker, InMemoryCircuitBreaker

T = TypeVar("T")


class NoProviderAvailable(Exception):
    """None of the targets in the chain has a configured provider."""


class AllCircuitsOpen(Exception):
    """Every configured provider in the chain is currently skipped by its circuit breaker."""


@dataclass(frozen=True)
class RouteResult:
    response: ChatResponse
    target: Target
    attempts: int


@dataclass(frozen=True)
class StreamResult:
    chunks: AsyncIterator[ChatChunk]  # starts with the already-fetched first chunk
    target: Target
    attempts: int


class FallbackRouter:
    def __init__(
        self,
        providers: dict[str, Provider],
        timeout_s: float = 30.0,
        backoff_base_s: float = 0.2,
        backoff_max_s: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        breaker: CircuitBreaker | None = None,
        on_fallback: Callable[[str, str], None] | None = None,
    ):
        self._providers = providers
        self._timeout_s = timeout_s
        self._base = backoff_base_s
        self._max = backoff_max_s
        self._sleep = sleep
        self._rng = rng or random.Random()
        self.breaker = breaker or InMemoryCircuitBreaker()
        self._on_fallback = on_fallback  # (failed provider, provider tried next)

    def _backoff(self, failures: int) -> float:
        """Full jitter: uniform(0, min(cap, base * 2^(failures-1)))."""
        return self._rng.uniform(0, min(self._max, self._base * 2 ** (failures - 1)))

    async def _next(self, provider: Provider, it: AsyncIterator[ChatChunk]) -> ChatChunk:
        """Next chunk under the per-provider timeout. Raises StopAsyncIteration at the end."""
        try:
            async with asyncio.timeout(self._timeout_s):
                return await anext(it)
        except TimeoutError as e:
            raise ProviderError(f"{provider.name} timed out", timeout=True) from e

    async def _chat_once(self, provider: Provider, req: ChatRequest) -> ChatResponse:
        try:
            async with asyncio.timeout(self._timeout_s):
                return await provider.chat(req)
        except TimeoutError as e:
            raise ProviderError(f"{provider.name} timed out", timeout=True) from e

    async def _first_chunk(
        self, provider: Provider, req: ChatRequest
    ) -> tuple[ChatChunk, AsyncIterator[ChatChunk]]:
        it = provider.stream(req)
        try:
            return await self._next(provider, it), it
        except StopAsyncIteration:
            await it.aclose()
            raise ProviderError(
                f"{provider.name} returned an empty stream", status_code=502
            ) from None
        except BaseException:
            await it.aclose()
            raise

    async def _route(
        self,
        req: ChatRequest,
        chain: list[Target],
        call: Callable[[Provider, ChatRequest], Awaitable[T]],
        *,
        defer_success: bool = False,
    ) -> tuple[T, Target, int]:
        """Try each target in order.

        Retryable errors (timeout/429/5xx) move on to the next target after a backoff;
        client errors (other 4xx) are raised immediately. If every target fails, the last
        error is raised. With `defer_success` the caller owns the breaker's success/release
        verdict for the winning target (streams are only healthy once they finish).
        """
        last_error: ProviderError | None = None
        last_failed: str | None = None
        attempts = 0
        skipped_open: list[str] = []
        for target in chain:
            provider = self._providers.get(target.provider)
            if provider is None:
                continue
            if not self.breaker.allow(target.provider):
                skipped_open.append(target.provider)
                continue
            try:
                if attempts:
                    if self._on_fallback and last_failed:
                        self._on_fallback(last_failed, target.provider)
                    await self._sleep(self._backoff(attempts))
                attempts += 1
                result = await call(provider, req.model_copy(update={"model": target.model}))
            except ProviderError as e:
                if not e.retryable:
                    # The provider answered; the request was bad. Not a health signal.
                    self.breaker.record_success(target.provider)
                    raise
                self.breaker.record_failure(target.provider)
                last_error, last_failed = e, target.provider
                continue
            except BaseException:
                self.breaker.release(target.provider)  # cancelled/crashed: free the probe slot
                raise
            if not defer_success:
                self.breaker.record_success(target.provider)
            return result, target, attempts
        if last_error is not None:
            raise last_error
        if skipped_open:
            raise AllCircuitsOpen(", ".join(skipped_open))
        raise NoProviderAvailable(", ".join(t.provider for t in chain))

    async def chat(self, req: ChatRequest, chain: list[Target]) -> RouteResult:
        response, target, attempts = await self._route(req, chain, self._chat_once)
        return RouteResult(response, target, attempts)

    async def stream(self, req: ChatRequest, chain: list[Target]) -> StreamResult:
        """Fallback applies only until the first chunk is in hand.

        Once a chunk exists the caller is about to send bytes to the client, and a switch
        would splice two different completions together, so later failures are raised from
        the returned iterator instead.
        """
        (first, it), target, attempts = await self._route(
            req, chain, self._first_chunk, defer_success=True
        )
        return StreamResult(self._relay(target, first, it), target, attempts)

    async def _relay(
        self, target: Target, first: ChatChunk, it: AsyncIterator[ChatChunk]
    ) -> AsyncIterator[ChatChunk]:
        provider = self._providers[target.provider]
        settled = False  # has the breaker received a verdict for this stream?
        try:
            yield first
            while True:
                try:
                    chunk = await self._next(provider, it)
                except StopAsyncIteration:
                    break
                yield chunk
            self.breaker.record_success(target.provider)
            settled = True
        except ProviderError as e:
            if e.retryable:
                self.breaker.record_failure(target.provider)
            else:
                self.breaker.record_success(target.provider)
            settled = True
            raise
        finally:
            if not settled:  # client disconnected / cancelled mid-stream
                self.breaker.release(target.provider)
            await it.aclose()
