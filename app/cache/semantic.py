"""Semantic cache: reuse a stored answer when a new prompt *means* nearly the same thing."""

import json
import re
import uuid
from dataclasses import dataclass

import numpy as np
from redis.asyncio import Redis

from app.cache.embedder import Embedder
from app.providers.base import ChatRequest, ChatResponse

_SPACES = re.compile(r"\s+")


def cacheable(req: ChatRequest) -> bool:
    """Only deterministic, non-streaming requests: with temperature 0 one stored answer is as
    good as a fresh one. An unset temperature means the provider's default (random), so no."""
    return req.temperature == 0 and not req.stream


def normalise(req: ChatRequest) -> str:
    """The text we embed: every message with its role, whitespace collapsed. The alias is not
    in the text; it is part of the Redis key, so entries never cross aliases."""
    return "\n".join(f"{m.role}: {_SPACES.sub(' ', m.content).strip()}" for m in req.messages)


def _params(req: ChatRequest) -> dict:
    # Settings that change the answer without changing the prompt's meaning.
    return {"top_p": req.top_p, "max_tokens": req.max_tokens}


@dataclass
class CacheHit:
    response: ChatResponse
    provider: str
    model: str
    similarity: float


@dataclass
class CacheLookup:
    hit: CacheHit | None
    vector: np.ndarray  # kept so a miss can be stored without embedding again


class SemanticCache:
    """Entries live in Redis as `sc:<alias>:<id>` JSON (embedding + response), each with a TTL,
    so expiry is Redis's job. Lookup scans the alias's entries and takes the best cosine
    similarity; it is O(entries), fine for a demo-sized cache (see ARCHITECTURE known gaps)."""

    def __init__(self, redis: Redis, embedder: Embedder, threshold: float, ttl_s: int):
        self.redis = redis
        self.embedder = embedder
        self.threshold = threshold
        self.ttl_s = ttl_s

    async def lookup(self, alias: str, req: ChatRequest) -> CacheLookup:
        vector = await self.embedder.embed(normalise(req))
        params = _params(req)
        keys = [k async for k in self.redis.scan_iter(match=f"sc:{alias}:*", count=500)]
        best, best_sim = None, -1.0
        if keys:
            for raw in await self.redis.mget(keys):
                if raw is None:  # expired between SCAN and MGET
                    continue
                entry = json.loads(raw)
                if entry["params"] != params:
                    continue
                sim = float(np.dot(vector, np.asarray(entry["embedding"], dtype=np.float32)))
                if sim > best_sim:
                    best, best_sim = entry, sim
        if best is None or best_sim < self.threshold:
            return CacheLookup(None, vector)
        hit = CacheHit(
            ChatResponse.model_validate(best["response"]),
            best["provider"],
            best["model"],
            best_sim,
        )
        return CacheLookup(hit, vector)

    async def store(
        self,
        alias: str,
        req: ChatRequest,
        vector: np.ndarray,
        response: ChatResponse,
        provider: str,
        model: str,
    ) -> None:
        entry = {
            "embedding": [float(x) for x in vector],
            "params": _params(req),
            "response": response.model_dump(),
            "provider": provider,
            "model": model,
        }
        await self.redis.set(f"sc:{alias}:{uuid.uuid4().hex}", json.dumps(entry), ex=self.ttl_s)
