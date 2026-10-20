import logging
from typing import Annotated

from fastapi import Depends, Request, Response
from redis.exceptions import RedisError

from app.auth.deps import require_api_key
from app.auth.store import KeyRecord
from app.errors import GatewayError
from app.ratelimit.limiter import RateLimitResult

log = logging.getLogger(__name__)


def rate_limit_headers(r: RateLimitResult) -> dict[str, str]:
    headers = {
        "x-ratelimit-limit-requests": str(r.limit_requests),
        "x-ratelimit-remaining-requests": str(r.remaining_requests),
        "x-ratelimit-reset-requests": f"{r.reset_requests_s}s",
    }
    if r.limit_tokens:
        headers |= {
            "x-ratelimit-limit-tokens": str(r.limit_tokens),
            "x-ratelimit-remaining-tokens": str(r.remaining_tokens),
            "x-ratelimit-reset-tokens": f"{r.reset_tokens_s}s",
        }
    return headers


async def enforce_rate_limit(
    request: Request, response: Response, key: Annotated[KeyRecord, Depends(require_api_key)]
) -> None:
    """Runs after authentication. 429 when over a limit; otherwise adds x-ratelimit-* headers.

    If Redis is unreachable we fail open (log and let the request through): a Redis outage
    should not take the whole gateway down, at the cost of losing limits while it lasts.
    """
    try:
        result = await request.app.state.rate_limiter.check(key.id)
    except (RedisError, OSError):
        log.exception("rate limiter unavailable; failing open")
        return
    headers = rate_limit_headers(result)
    if not result.allowed:
        by_requests = result.reason == "requests"
        raise GatewayError(
            429,
            f"{'Request rate' if by_requests else 'Daily token budget'} limit exceeded. "
            f"Retry in {result.retry_after_s}s.",
            "rate_limit_error",
            "rate_limit_exceeded" if by_requests else "token_quota_exceeded",
            headers={**headers, "retry-after": str(result.retry_after_s)},
        )
    request.state.rate_limit_headers = headers  # for responses FastAPI can't add headers to
    response.headers.update(headers)


async def record_token_usage(request: Request, tokens: int) -> None:
    try:
        await request.app.state.rate_limiter.record_tokens(request.state.api_key.id, tokens)
    except (RedisError, OSError):
        log.exception("could not record token usage")
