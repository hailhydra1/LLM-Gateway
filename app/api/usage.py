from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.auth.deps import require_api_key
from app.auth.store import KeyRecord
from app.errors import GatewayError

router = APIRouter(prefix="/v1")


class UsageDay(BaseModel):
    date: date
    provider: str
    requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float


class UsageTotals(BaseModel):
    requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float


class UsageResponse(BaseModel):
    object: str = "usage"
    notional: bool = True  # prices are paid-tier list prices; the providers are on free tiers
    start: date
    end: date
    data: list[UsageDay]
    totals: UsageTotals


@router.get("/usage", response_model=UsageResponse)
async def usage(
    request: Request,
    key: Annotated[KeyRecord, Depends(require_api_key)],
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> UsageResponse:
    """This key's answered requests, spend and tokens per UTC day and provider.

    `from` and `to` are inclusive dates (YYYY-MM-DD); default is the last 30 days.
    """
    today = datetime.now(UTC).date()
    to = to or today
    from_ = from_ or to - timedelta(days=29)
    if from_ > to:
        raise GatewayError(
            400, "'from' must not be after 'to'.", "invalid_request_error", "invalid_request"
        )
    start = datetime.combine(from_, time.min, UTC)
    end = datetime.combine(to + timedelta(days=1), time.min, UTC)

    await request.app.state.request_logger.flush()  # include requests still waiting to be written
    rows = await request.app.state.request_log_store.usage(key.id, start, end)
    data = [
        UsageDay(
            date=r.day,
            provider=r.provider,
            requests=r.requests,
            prompt_tokens=r.prompt_tokens,
            completion_tokens=r.completion_tokens,
            total_tokens=r.prompt_tokens + r.completion_tokens,
            cost_usd=r.cost_usd,
        )
        for r in rows
    ]
    prompt = sum(d.prompt_tokens for d in data)
    completion = sum(d.completion_tokens for d in data)
    return UsageResponse(
        start=from_,
        end=to,
        data=data,
        totals=UsageTotals(
            requests=sum(d.requests for d in data),
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=prompt + completion,
            cost_usd=sum(d.cost_usd for d in data),
        ),
    )
