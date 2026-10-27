"""Public playground endpoints: no API key, but a per-IP daily limit and a global daily cap.

Whatever goes wrong (limits used up, providers down, Redis down) the visitor gets a 200 with a
friendly notice and, where possible, a saved example answer; only a malformed body is a 400.
"""

import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints

from app.accounting.pricing import cost_usd
from app.cache.semantic import cacheable
from app.demo.examples import EXAMPLES, find_example
from app.providers.base import ChatRequest, Message
from app.providers.mock import MockProvider
from app.routing.aliases import resolve
from app.routing.fallback import FallbackRouter

router = APIRouter(prefix="/demo")
log = logging.getLogger(__name__)

MAX_PROMPT_CHARS = 500
SYSTEM_PROMPT = "You are a helpful assistant. Answer in at most three short sentences."

Prompt = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PROMPT_CHARS)
]
# Chosen by the browser (a random id kept in its storage); there are no accounts to tie it to.
SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]

NOTICES = {
    "ip": "You've used all {limit} of your free live requests for today.",
    "global": "The demo has reached its daily limit for all visitors.",
    "providers_down": "The model providers couldn't answer right now.",
    "unavailable": "The demo's request counter is unavailable right now.",
}


class DemoChatRequest(BaseModel):
    prompt: Prompt
    session_id: SessionId | None = None  # needed for the simulated outage to apply


class DemoChatResponse(BaseModel):
    source: Literal["live", "example", "none"]  # "none": nothing to show, see `notice`
    answer: str | None
    notice: str | None = None
    reason: Literal["ip", "global", "providers_down", "unavailable"] | None = None
    examples: list[str] = []  # offered when there is no answer to show
    provider: str | None = None
    model: str | None = None
    cache: Literal["hit", "miss"] | None = None  # None: not eligible, or the cache failed
    latency_ms: int | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None
    failed_over_from: str | None = None  # the chain's first provider, when another one answered
    outage: bool = False  # was the simulated outage on for this request
    ip_limit: int
    ip_remaining: int | None = None


class OutageRequest(BaseModel):
    session_id: SessionId
    enabled: bool


class OutageResponse(BaseModel):
    enabled: bool
    expires_in_s: int | None = None
    notice: str | None = None


def client_ip(request: Request, trusted_hops: int) -> str:
    """With `trusted_hops` proxies in front, the client is that many entries from the right of
    X-Forwarded-For (anything further left is client-supplied and spoofable)."""
    if trusted_hops > 0:
        parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",")]
        parts = [p for p in parts if p]
        if len(parts) >= trusted_hops:
            return parts[-trusted_hops]
    return request.client.host if request.client else "unknown"


def _degraded(
    request: Request, prompt: str, reason: str, remaining: int | None
) -> DemoChatResponse:
    """The friendly answer for when a live one isn't possible: a saved example if the prompt
    is one of them, otherwise a notice pointing at the examples."""
    settings = request.app.state.settings
    notice = NOTICES[reason].format(limit=settings.demo_ip_daily_limit)
    example = find_example(prompt)
    if example is not None:
        notice += " Showing a saved example answer instead."
    else:
        notice += " Try one of the example prompts to see a saved answer."
    request.app.state.metrics.demo_request("example" if example else "none")
    return DemoChatResponse(
        source="example" if example else "none",
        answer=example.answer if example else None,
        notice=notice,
        reason=reason,
        examples=[] if example else [e.prompt for e in EXAMPLES],
        ip_limit=settings.demo_ip_daily_limit,
        ip_remaining=remaining,
    )


def _outage_router(request: Request, primary: str) -> FallbackRouter:
    """A router in which `primary` is down. It's built per request, with its own fresh breaker,
    so one visitor's pretend outage can't trip the real breaker or affect anyone else."""
    app = request.app
    settings = app.state.settings
    down = MockProvider(name=primary)
    down.down = True
    return FallbackRouter(
        {**app.state.providers, primary: down},
        timeout_s=settings.provider_timeout_s,
        backoff_base_s=settings.backoff_base_s,
        backoff_max_s=settings.backoff_max_s,
    )


async def _outage_active(request: Request, session_id: str | None) -> bool:
    if session_id is None:
        return False
    try:
        return await request.app.state.demo_store.outage_active(session_id)
    except Exception:
        log.exception("demo outage lookup failed; treating the outage as off")
        return False


async def _live(
    request: Request, prompt: str, session_id: str | None, remaining: int
) -> DemoChatResponse:
    app = request.app
    settings = app.state.settings
    alias = settings.demo_alias
    chain = resolve(alias, app.state.aliases)
    if chain is None:
        raise RuntimeError(f"DEMO_ALIAS {alias!r} is not a known model alias")
    req = ChatRequest(
        model=alias,
        messages=[
            Message(role="system", content=SYSTEM_PROMPT),
            Message(role="user", content=prompt),
        ],
        temperature=0,  # deterministic, so repeated or paraphrased prompts can hit the cache
        max_tokens=settings.demo_max_tokens,
    )
    outage = await _outage_active(request, session_id)
    started = time.perf_counter()

    cache, lookup = app.state.cache, None
    if cache is not None and cacheable(req):
        try:
            lookup = await cache.lookup(alias, req)
        except Exception:
            log.exception("demo cache lookup failed; continuing without cache")
        else:
            app.state.metrics.cache_lookup(lookup.hit is not None)

    if lookup is not None and lookup.hit is not None:
        hit = lookup.hit
        response, target_provider, target_model, cache_state = (
            hit.response,
            hit.provider,
            hit.model,
            "hit",
        )
        usage, cost = None, 0.0  # nothing was spent on a hit
    else:
        gateway_router = _outage_router(request, chain[0].provider) if outage else app.state.router
        result = await gateway_router.chat(req, chain)
        response, target_provider, target_model = (
            result.response,
            result.target.provider,
            result.target.model,
        )
        usage = result.response.usage
        cost = cost_usd(target_provider, target_model, usage.prompt_tokens, usage.completion_tokens)
        cache_state = "miss" if lookup is not None else None
        if lookup is not None:
            try:
                await cache.store(
                    alias, req, lookup.vector, response, target_provider, target_model
                )
            except Exception:
                log.exception("demo cache store failed")

    app.state.metrics.demo_request("cache" if cache_state == "hit" else "live")
    return DemoChatResponse(
        source="live",
        answer=response.choices[0].message.content,
        provider=target_provider,
        model=target_model,
        cache=cache_state,
        latency_ms=round((time.perf_counter() - started) * 1000),
        prompt_tokens=usage.prompt_tokens if usage else 0,
        completion_tokens=usage.completion_tokens if usage else 0,
        cost_usd=cost,
        failed_over_from=chain[0].provider if target_provider != chain[0].provider else None,
        outage=outage,
        ip_limit=settings.demo_ip_daily_limit,
        ip_remaining=remaining,
    )


@router.get("/examples")
async def examples() -> dict[str, list[str]]:
    return {"examples": [e.prompt for e in EXAMPLES]}


@router.post("/chat", response_model=DemoChatResponse)
async def demo_chat(body: DemoChatRequest, request: Request) -> DemoChatResponse:
    settings = request.app.state.settings
    ip = client_ip(request, settings.demo_trusted_proxy_hops)
    try:
        quota = await request.app.state.demo_store.acquire(ip)
    except Exception:
        # Without a working counter the global cap can't be enforced, so don't call providers.
        log.exception("demo quota check failed; serving examples only")
        return _degraded(request, body.prompt, "unavailable", None)
    if not quota.allowed:
        return _degraded(request, body.prompt, quota.reason or "global", quota.ip_remaining)
    try:
        return await _live(request, body.prompt, body.session_id, quota.ip_remaining)
    except Exception:
        log.exception("demo live request failed")
        return _degraded(request, body.prompt, "providers_down", quota.ip_remaining)


@router.post("/outage", response_model=OutageResponse)
async def demo_outage(body: OutageRequest, request: Request) -> OutageResponse:
    store = request.app.state.demo_store
    try:
        await store.set_outage(body.session_id, body.enabled)
    except Exception:
        log.exception("demo outage toggle failed")
        return OutageResponse(
            enabled=False, notice="Couldn't change the simulated outage right now. Try again soon."
        )
    return OutageResponse(
        enabled=body.enabled,
        expires_in_s=store.outage_ttl_s if body.enabled else None,
    )
