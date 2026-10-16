"""Deterministic provider for tests, load tests and the public demo's outage toggle."""

import asyncio
import random
import time
import uuid
from collections.abc import AsyncIterator

from app.providers.base import (
    ChatChunk,
    ChatRequest,
    ChatResponse,
    Choice,
    ChoiceMessage,
    ChunkChoice,
    Delta,
    Provider,
    ProviderError,
    Usage,
)


class MockProvider(Provider):
    def __init__(
        self,
        name: str = "mock",
        latency_s: float = 0.0,
        failure_rate: float = 0.0,
        failure_status: int | None = 503,
        reply: str = "mock response",
        seed: int | None = None,
    ):
        self.name = name
        self.latency_s = latency_s
        self.failure_rate = failure_rate
        self.failure_status = failure_status
        self.reply = reply
        self.down = False  # flip to simulate a hard outage
        self.calls = 0
        self._rng = random.Random(seed)

    async def _maybe_fail(self) -> None:
        self.calls += 1
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        if self.down or self._rng.random() < self.failure_rate:
            raise ProviderError(f"{self.name} simulated failure", status_code=self.failure_status)

    async def chat(self, req: ChatRequest) -> ChatResponse:
        await self._maybe_fail()
        prompt_tokens = sum(len(m.content.split()) for m in req.messages)
        completion_tokens = len(self.reply.split())
        return ChatResponse(
            id=f"chatcmpl-{uuid.uuid4().hex}",
            created=int(time.time()),
            model=req.model,
            choices=[Choice(message=ChoiceMessage(content=self.reply))],
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
        )

    async def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]:
        await self._maybe_fail()
        chunk_id, created = f"chatcmpl-{uuid.uuid4().hex}", int(time.time())
        words = self.reply.split()
        for i, word in enumerate(words):
            yield ChatChunk(
                id=chunk_id,
                created=created,
                model=req.model,
                choices=[
                    ChunkChoice(
                        delta=Delta(
                            role="assistant" if i == 0 else None,
                            content=word + ("" if i == len(words) - 1 else " "),
                        )
                    )
                ],
            )
        yield ChatChunk(
            id=chunk_id,
            created=created,
            model=req.model,
            choices=[ChunkChoice(delta=Delta(), finish_reason="stop")],
        )
