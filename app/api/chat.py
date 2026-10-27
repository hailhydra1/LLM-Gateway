import json
import logging
from collections.abc import AsyncIterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse

from app.accounting.pricing import cost_usd
from app.auth.deps import require_api_key
from app.cache.semantic import cacheable
from app.errors import GatewayError, error_body
from app.providers.base import ChatChunk, ChatRequest, ChatResponse, ProviderError
from app.ratelimit.deps import enforce_rate_limit, record_token_usage
from app.routing.aliases import resolve
from app.routing.fallback import AllCircuitsOpen, NoProviderAvailable

router = APIRouter(dependencies=[Depends(require_api_key), Depends(enforce_rate_limit)])
log = logging.getLogger(__name__)


@contextmanager
def _translate_errors(alias: str):
    """Routing/provider failures -> OpenAI-style gateway errors."""
    try:
        yield
    except NoProviderAvailable as e:
        raise GatewayError(
            503,
            f"No configured provider for alias '{alias}' (tried: {e}).",
            "api_error",
            "provider_unavailable",
        ) from e
    except AllCircuitsOpen as e:
        raise GatewayError(
            503,
            f"All providers for alias '{alias}' are temporarily unavailable ({e}).",
            "api_error",
            "providers_unavailable",
        ) from e
    except ProviderError as e:
        if not e.retryable:
            # Client error (e.g. 400/401/404 upstream): surface it, don't mask it as ours.
            raise GatewayError(
                e.status_code, str(e), "invalid_request_error", "upstream_rejected"
            ) from e
        status = 504 if e.timeout else 502
        raise GatewayError(status, str(e), "api_error", "upstream_failure") from e


def _sse(data: str) -> str:
    return f"data: {data}\n\n"


def _chunk_json(chunk: ChatChunk) -> str:
    d = chunk.model_dump()
    for choice in d["choices"]:  # OpenAI omits unset delta fields rather than sending nulls
        choice["delta"] = {k: v for k, v in choice["delta"].items() if v is not None}
    return json.dumps(d)


async def _events(chunks: AsyncIterator[ChatChunk], log_fields: dict) -> AsyncIterator[str]:
    try:
        async for chunk in chunks:
            yield _sse(_chunk_json(chunk))
    except ProviderError as e:
        # Headers and chunks are already on the wire, so we can't change the status or fall
        # back; tell the client in-band and end the stream without [DONE].
        log.warning("stream failed mid-flight: %s", e)
        code = "upstream_timeout" if e.timeout else "upstream_failure"
        log_fields["status"] = 504 if e.timeout else 502  # the 200 on the wire was a lie
        yield _sse(json.dumps(error_body(str(e), "api_error", code)))
        return
    yield _sse("[DONE]")


@router.post("/v1/chat/completions", response_model=ChatResponse)
async def chat_completions(req: ChatRequest, request: Request, response: Response):
    log_fields = request.state.log_fields = {"alias": req.model}  # read by RequestLogMiddleware
    chain = resolve(req.model, request.app.state.aliases)
    if chain is None:
        raise GatewayError(
            404, f"Unknown model alias '{req.model}'.", "invalid_request_error", "model_not_found"
        )
    gateway_router = request.app.state.router

    if req.stream:
        with _translate_errors(req.model):
            streamed = await gateway_router.stream(req, chain)
        log_fields.update(provider=streamed.target.provider, model=streamed.target.model)
        return StreamingResponse(
            _events(streamed.chunks, log_fields),
            media_type="text/event-stream",
            headers={
                "x-gateway-provider": streamed.target.provider,
                "cache-control": "no-cache",
                **getattr(request.state, "rate_limit_headers", {}),
            },
        )

    cache = request.app.state.cache
    lookup = None
    if cache is not None and cacheable(req):
        try:
            lookup = await cache.lookup(req.model, req)
        except Exception:  # a broken cache must never break requests
            log.exception("cache lookup failed; continuing without cache")
        else:
            response.headers["x-gateway-cache"] = "hit" if lookup.hit else "miss"
            request.app.state.metrics.cache_lookup(lookup.hit is not None)
            if lookup.hit:
                hit = lookup.hit
                response.headers["x-gateway-provider"] = hit.provider
                # No provider call, so no tokens or spend: nothing added to the daily budget.
                log_fields.update(
                    provider=hit.provider,
                    model=hit.model,
                    cost_usd=0.0,
                    cache_hit=True,
                )
                return hit.response

    with _translate_errors(req.model):
        result = await gateway_router.chat(req, chain)
    if lookup is not None:
        try:
            await cache.store(
                req.model,
                req,
                lookup.vector,
                result.response,
                result.target.provider,
                result.target.model,
            )
        except Exception:
            log.exception("cache store failed")
    response.headers["x-gateway-provider"] = result.target.provider
    usage = result.response.usage
    log_fields.update(
        provider=result.target.provider,
        model=result.target.model,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cost_usd=cost_usd(
            result.target.provider,
            result.target.model,
            usage.prompt_tokens,
            usage.completion_tokens,
        ),
    )
    await record_token_usage(request, usage.total_tokens)
    return result.response
