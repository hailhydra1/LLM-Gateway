"""Gemini uses its native generateContent API; this adapter maps it to/from OpenAI shapes."""

import json
import time
import uuid
from collections.abc import AsyncIterator

import httpx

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

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

_FINISH_REASONS = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
}


def to_gemini_body(req: ChatRequest) -> dict:
    system = [m.content for m in req.messages if m.role == "system"]
    contents = [
        {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
        for m in req.messages
        if m.role != "system"
    ]
    body: dict = {"contents": contents}
    if system:
        body["systemInstruction"] = {"parts": [{"text": "\n".join(system)}]}
    config = {
        "temperature": req.temperature,
        "topP": req.top_p,
        "maxOutputTokens": req.max_tokens,
    }
    config = {k: v for k, v in config.items() if v is not None}
    if config:
        body["generationConfig"] = config
    return body


def _text(candidate: dict) -> str:
    parts = candidate.get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts)


def _finish(candidate: dict) -> str | None:
    reason = candidate.get("finishReason")
    return _FINISH_REASONS.get(reason, "stop") if reason else None


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        base_url: str = GEMINI_BASE_URL,
        timeout: float = 30.0,
    ):
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._base = base_url
        self._headers = {"x-goog-api-key": api_key}

    async def chat(self, req: ChatRequest) -> ChatResponse:
        url = f"{self._base}/models/{req.model}:generateContent"
        try:
            resp = await self._client.post(url, json=to_gemini_body(req), headers=self._headers)
        except httpx.TimeoutException as e:
            raise ProviderError("gemini timeout", timeout=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"gemini transport error: {e}") from e
        if resp.status_code != 200:
            raise ProviderError(
                f"gemini returned {resp.status_code}: {resp.text[:300]}",
                status_code=resp.status_code,
            )
        data = resp.json()
        candidates = data.get("candidates") or [{}]
        usage = data.get("usageMetadata", {})
        return ChatResponse(
            id=f"chatcmpl-{uuid.uuid4().hex}",
            created=int(time.time()),
            model=req.model,
            choices=[
                Choice(
                    index=i,
                    message=ChoiceMessage(content=_text(c)),
                    finish_reason=_finish(c) or "stop",
                )
                for i, c in enumerate(candidates)
            ],
            usage=Usage(
                prompt_tokens=usage.get("promptTokenCount", 0),
                completion_tokens=usage.get("candidatesTokenCount", 0),
                total_tokens=usage.get("totalTokenCount", 0),
            ),
        )

    async def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]:
        url = f"{self._base}/models/{req.model}:streamGenerateContent"
        chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())
        first = True
        try:
            async with self._client.stream(
                "POST",
                url,
                params={"alt": "sse"},
                json=to_gemini_body(req),
                headers=self._headers,
            ) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise ProviderError(
                        f"gemini returned {resp.status_code}", status_code=resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    candidate = (json.loads(line[5:]).get("candidates") or [{}])[0]
                    yield ChatChunk(
                        id=chunk_id,
                        created=created,
                        model=req.model,
                        choices=[
                            ChunkChoice(
                                delta=Delta(
                                    role="assistant" if first else None,
                                    content=_text(candidate) or None,
                                ),
                                finish_reason=_finish(candidate),
                            )
                        ],
                    )
                    first = False
        except httpx.TimeoutException as e:
            raise ProviderError("gemini timeout", timeout=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"gemini transport error: {e}") from e
