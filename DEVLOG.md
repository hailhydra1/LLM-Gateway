# DEVLOG

2026-10-15 — 1.1 skeleton — FastAPI app factory, /health, pydantic-settings, ruff/pytest config, Dockerfile, compose (app+redis+postgres); pytest and ruff pass locally ; docker compose up verified, /health ok
2026-10-15 — 1.2 providers — Provider ABC, OpenAI-shaped models, Groq (passthrough), Gemini (native API mapping), MockProvider (latency/failure/down flag); ProviderError.retryable encodes fallback policy — streaming usage tokens not yet captured
2026-10-16 — 1.3 chat completions — POST /v1/chat/completions (non-streaming), alias->provider/model map, OpenAI-style errors, upstream error text preserved; openai client test + live smoke on both providers — Gemini free-tier models 503 under load (motivates 2.1); aliases hardcoded, maybe env-configurable later
2026-10-16 — aliases via env — MODEL_ALIASES=alias=provider:model,... parsed at startup (blank=defaults, mock always present, malformed=fail fast); 37 tests pass, live smoke ok — none
