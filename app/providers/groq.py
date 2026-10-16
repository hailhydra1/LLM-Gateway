"""Groq exposes an OpenAI-compatible API, so mapping is mostly passthrough."""

import json
from collections.abc import AsyncIterator

import httpx

from app.providers.base import ChatChunk, ChatRequest, ChatResponse, Provider, ProviderError

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


def _body(req: ChatRequest, model: str | None = None) -> dict:
    body = req.model_dump(exclude_none=True)
    body["model"] = model or req.model
    return body


class GroqProvider(Provider):
    name = "groq"

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        base_url: str = GROQ_BASE_URL,
        timeout: float = 30.0,
    ):
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._url = f"{base_url}/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def chat(self, req: ChatRequest) -> ChatResponse:
        body = _body(req) | {"stream": False}
        try:
            resp = await self._client.post(self._url, json=body, headers=self._headers)
        except httpx.TimeoutException as e:
            raise ProviderError("groq timeout", timeout=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"groq transport error: {e}") from e
        if resp.status_code != 200:
            raise ProviderError(
                f"groq returned {resp.status_code}: {resp.text[:300]}",
                status_code=resp.status_code,
            )
        return ChatResponse.model_validate(resp.json())

    async def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]:
        body = _body(req) | {"stream": True}
        try:
            async with self._client.stream(
                "POST", self._url, json=body, headers=self._headers
            ) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise ProviderError(
                        f"groq returned {resp.status_code}", status_code=resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    yield ChatChunk.model_validate(json.loads(data))
        except httpx.TimeoutException as e:
            raise ProviderError("groq timeout", timeout=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"groq transport error: {e}") from e
