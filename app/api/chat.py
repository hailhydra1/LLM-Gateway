from fastapi import APIRouter, Request

from app.errors import GatewayError
from app.providers.base import ChatRequest, ChatResponse, ProviderError
from app.routing.aliases import resolve

router = APIRouter()


@router.post("/v1/chat/completions", response_model=ChatResponse)
async def chat_completions(req: ChatRequest, request: Request) -> ChatResponse:
    if req.stream:
        raise GatewayError(
            400, "Streaming is not supported yet.", "invalid_request_error", "stream_unsupported"
        )

    target = resolve(req.model, request.app.state.aliases)
    if target is None:
        raise GatewayError(
            404, f"Unknown model alias '{req.model}'.", "invalid_request_error", "model_not_found"
        )

    provider = request.app.state.providers.get(target.provider)
    if provider is None:
        raise GatewayError(
            503,
            f"Provider '{target.provider}' is not configured.",
            "api_error",
            "provider_unavailable",
        )

    try:
        return await provider.chat(req.model_copy(update={"model": target.model}))
    except ProviderError as e:
        if not e.retryable:
            # Client error (e.g. 400/401/404 upstream): surface it, don't mask it as ours.
            raise GatewayError(
                e.status_code, str(e), "invalid_request_error", "upstream_rejected"
            ) from e
        status = 504 if e.timeout else 502
        raise GatewayError(status, str(e), "api_error", "upstream_failure") from e
