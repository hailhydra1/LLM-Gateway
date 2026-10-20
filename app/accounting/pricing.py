"""Notional cost per request.

Prices are the providers' *paid-tier* list prices in USD per 1M tokens. Both providers are used
on free tiers, so these numbers say what the traffic would cost, not what was billed.

Source: third-party price trackers as of 2026-10-20 (not the providers' own pages, which were
not reachable from the tooling). Verify against https://groq.com/pricing and
https://ai.google.dev/gemini-api/docs/pricing before quoting them anywhere.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input_per_m: float
    output_per_m: float


PRICES: dict[tuple[str, str], Price] = {
    ("groq", "openai/gpt-oss-20b"): Price(0.075, 0.30),
    ("gemini", "gemini-3.5-flash"): Price(1.50, 9.00),
    ("mock", "mock-model"): Price(0.0, 0.0),
}


def cost_usd(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """None when the model has no price listed: unknown is not the same as free."""
    price = PRICES.get((provider, model))
    if price is None:
        return None
    return (prompt_tokens * price.input_per_m + completion_tokens * price.output_per_m) / 1e6
