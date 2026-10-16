import json

import httpx
import pytest
import respx

from app.providers import (
    ChatRequest,
    GeminiProvider,
    GroqProvider,
    MockProvider,
    ProviderError,
)
from app.providers.gemini import GEMINI_BASE_URL
from app.providers.groq import GROQ_BASE_URL

GROQ_URL = f"{GROQ_BASE_URL}/chat/completions"
REQ = ChatRequest(
    model="llama-3.1-8b-instant",
    messages=[
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "Bye?"},
    ],
    temperature=0,
    max_tokens=50,
)


def sse(*events: dict | str) -> str:
    return "".join(
        f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events
    )


# ---------- Groq ----------


@respx.mock
async def test_groq_chat_maps_request_and_response():
    route = respx.post(GROQ_URL).respond(
        200,
        json={
            "id": "x",
            "object": "chat.completion",
            "created": 1,
            "model": "llama-3.1-8b-instant",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Bye"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8},
        },
    )
    out = await GroqProvider("key").chat(REQ)

    sent = json.loads(route.calls[0].request.content)
    assert route.calls[0].request.headers["authorization"] == "Bearer key"
    assert sent["model"] == "llama-3.1-8b-instant"
    assert sent["temperature"] == 0 and sent["max_tokens"] == 50
    assert sent["stream"] is False
    assert len(sent["messages"]) == 4
    assert out.choices[0].message.content == "Bye"
    assert out.usage.total_tokens == 8


@pytest.mark.parametrize(
    ("status", "retryable"), [(400, False), (401, False), (429, True), (503, True)]
)
@respx.mock
async def test_groq_error_status_mapping(status, retryable):
    respx.post(GROQ_URL).respond(status)
    with pytest.raises(ProviderError) as ei:
        await GroqProvider("key").chat(REQ)
    assert ei.value.status_code == status
    assert ei.value.retryable is retryable


@respx.mock
async def test_groq_timeout_is_retryable():
    respx.post(GROQ_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderError) as ei:
        await GroqProvider("key").chat(REQ)
    assert ei.value.timeout and ei.value.retryable


@respx.mock
async def test_groq_stream_parses_sse():
    def chunk(delta, finish=None):
        return {
            "id": "x",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    respx.post(GROQ_URL).respond(
        200,
        content=sse(
            chunk({"role": "assistant", "content": "Hel"}),
            chunk({"content": "lo"}),
            chunk({}, "stop"),
            "[DONE]",
        ),
    )
    chunks = [c async for c in GroqProvider("key").stream(REQ)]
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == "Hello"
    assert chunks[-1].choices[0].finish_reason == "stop"


# ---------- Gemini ----------

GEM_MODEL = "gemini-1.5-flash"
GEM_REQ = REQ.model_copy(update={"model": GEM_MODEL})
GEM_URL = f"{GEMINI_BASE_URL}/models/{GEM_MODEL}:generateContent"


@respx.mock
async def test_gemini_chat_maps_request_and_response():
    route = respx.post(GEM_URL).respond(
        200,
        json={
            "candidates": [
                {
                    "content": {"parts": [{"text": "Good"}, {"text": "bye"}]},
                    "finishReason": "MAX_TOKENS",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 9,
                "candidatesTokenCount": 2,
                "totalTokenCount": 11,
            },
        },
    )
    out = await GeminiProvider("gkey").chat(GEM_REQ)

    req = route.calls[0].request
    sent = json.loads(req.content)
    assert req.headers["x-goog-api-key"] == "gkey"
    assert sent["systemInstruction"] == {"parts": [{"text": "Be brief."}]}
    assert [c["role"] for c in sent["contents"]] == ["user", "model", "user"]
    assert sent["generationConfig"] == {"temperature": 0, "maxOutputTokens": 50}

    assert out.model == GEM_MODEL
    assert out.choices[0].message.content == "Goodbye"
    assert out.choices[0].finish_reason == "length"
    u = out.usage
    assert (u.prompt_tokens, u.completion_tokens, u.total_tokens) == (9, 2, 11)


@pytest.mark.parametrize(("status", "retryable"), [(400, False), (429, True), (500, True)])
@respx.mock
async def test_gemini_error_status_mapping(status, retryable):
    respx.post(GEM_URL).respond(status)
    with pytest.raises(ProviderError) as ei:
        await GeminiProvider("gkey").chat(GEM_REQ)
    assert ei.value.retryable is retryable


@respx.mock
async def test_gemini_stream_maps_to_openai_chunks():
    url = f"{GEMINI_BASE_URL}/models/{GEM_MODEL}:streamGenerateContent"
    respx.post(url).respond(
        200,
        content=sse(
            {"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]},
            {"candidates": [{"content": {"parts": [{"text": "lo"}]}, "finishReason": "STOP"}]},
        ),
    )
    chunks = [c async for c in GeminiProvider("gkey").stream(GEM_REQ)]
    assert chunks[0].choices[0].delta.role == "assistant"
    assert chunks[1].choices[0].delta.role is None
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == "Hello"
    assert chunks[-1].choices[0].finish_reason == "stop"


# ---------- Mock ----------


async def test_mock_success_and_stream():
    p = MockProvider(reply="one two three")
    out = await p.chat(REQ)
    assert out.choices[0].message.content == "one two three"
    chunks = [c async for c in p.stream(REQ)]
    text = "".join(c.choices[0].delta.content or "" for c in chunks)
    assert text == "one two three"


async def test_mock_failure_modes():
    p = MockProvider(failure_rate=1.0, failure_status=503)
    with pytest.raises(ProviderError) as ei:
        await p.chat(REQ)
    assert ei.value.retryable

    q = MockProvider()
    q.down = True
    with pytest.raises(ProviderError):
        await q.chat(REQ)


async def test_mock_latency():
    import time

    p = MockProvider(latency_s=0.05)
    t = time.perf_counter()
    await p.chat(REQ)
    assert time.perf_counter() - t >= 0.05
