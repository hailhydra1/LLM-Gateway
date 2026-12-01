# LLM Gateway — Project Plan

> Put this file at the repo root as `PLAN.md`. It is the single source of truth for what to build.

## Instructions for Claude (read first in every session)

1. Read this file, then the **Status** section, then the last entries in `DEVLOG.md` (create it if missing).
2. Work on the **first unchecked feature** in the earliest unfinished phase, unless the user names a different one.
3. For each feature: briefly explain the design → implement it → add/update tests → run tests → walk the user through the key code so they can explain it in an interview.
4. A feature is done only when its **Done when** criteria pass. Then tick its box, update **Status**, and append one line to `DEVLOG.md` (`YYYY-MM-DD — feature — what changed — open questions`), and **update `ARCHITECTURE.md`** (folder tree, flows, files/functions, config, tests, gaps) in the same change. Do this for any structural change, not only plan features.
5. Never invent benchmark numbers. Any metric in the README or resume must come from a script in this repo and be recorded in `BENCHMARKS.md`.
6. Keep the stack below unless the user agrees to change it. If a phase reveals a better approach, propose it and update this file only after the user agrees.
7. Do NOT commit or push (the user does that). When a feature is done, say it is ready to commit.

## Status

- **Current phase:** 6
- **Last completed feature:** 6.3 (next: 6.4, code ready, not deployed). 6.3's "live data from the deployed backend" check is deferred to 6.4 (nothing is deployed yet); it was verified against a local backend with synthetic stats.
- **Notes / decisions:** Local Python is 3.11, so `requires-python >=3.11`; Docker image uses 3.12. `docker compose up` verified (app+redis+postgres healthy, /health ok). Model names churn: verified live 2026-10-16 — fast=groq openai/gpt-oss-20b, smart=gemini-3.5-flash (llama-3.1-8b-instant and gemini-2.5-flash are gone; gemini-flash-latest was overloaded). Re-check via the providers' /models endpoints if 404s appear.

---

## What this project is

An OpenAI-compatible API gateway that sits between apps and LLM providers. It provides:
- provider fallback with a circuit breaker,
- per-key rate limiting,
- token and cost accounting,
- semantic caching.

It also has a public playground where visitors can send prompts, see which provider answered and whether the cache was hit, and simulate a provider outage to watch failover happen.

**Why it exists (resume angle):** it shows backend depth (concurrency, Redis, failure handling, load testing) on an LLM-flavoured problem. Project 2 (CorpGraph MCP) routes its LLM calls through this gateway.

## Stack

| Area | Choice |
|---|---|
| Language / API | Python 3.12, FastAPI, httpx (async), pydantic-settings |
| Providers | Groq, Google Gemini (both have free tiers) |
| Rate limit + cache store | Redis (Upstash free tier in prod, local Redis in dev) |
| Database | PostgreSQL (Neon free tier in prod), SQLAlchemy 2.0 + Alembic |
| Embeddings | `all-MiniLM-L6-v2` on ONNX Runtime, run locally in the container (changed from sentence-transformers/PyTorch on 2026-12-01 to fit 512 MB) |
| Testing / quality | pytest, pytest-asyncio, respx (HTTP mocking), ruff |
| Load testing | Locust |
| Metrics | prometheus-client |
| Frontend | React + Vite + TypeScript, Recharts |
| Deploy | Docker; backend on Render free tier (new Hugging Face Docker Spaces need PRO); frontend on Vercel |
| CI | GitHub Actions |

## Repo layout (target)

```
gateway/
  app/
    main.py            # FastAPI app factory
    config.py          # settings
    api/               # routes: chat, admin, usage, demo, health
    providers/         # base.py, groq.py, gemini.py, mock.py
    routing/           # fallback.py, circuit_breaker.py
    ratelimit/
    cache/             # semantic cache
    accounting/        # pricing table, cost calc
    db/                # models, session, migrations
  tests/
  bench/               # replay set, cache benchmark, locustfile
  frontend/
  docker-compose.yml
  Dockerfile
  PLAN.md  DEVLOG.md  BENCHMARKS.md  README.md
```

---

## Phase 1 — Core proxy

- [x] **1.1 Project skeleton.** FastAPI app factory, `/health`, settings from `.env`, ruff, pytest, Dockerfile, and `docker-compose.yml` with app + Redis + Postgres.
  - *Done when:* `docker compose up` serves `/health`, and `pytest` and `ruff` pass.
- [x] **1.2 Provider interface + adapters.** An abstract `Provider` with `async chat(req) -> ChatResponse` and `async stream(req)`. Implement `GroqProvider`, `GeminiProvider` and a `MockProvider` (configurable latency and failure). Normalise everything to OpenAI request/response shapes.
  - *Done when:* unit tests (respx) cover request/response mapping for each adapter.
- [x] **1.3 `POST /v1/chat/completions` (non-streaming).** Validates an OpenAI-format request and calls the configured provider. Maps model aliases (e.g. `fast`, `smart`) to provider models.
  - *Done when:* the official `openai` Python client, pointed at the gateway's `base_url`, gets a valid response.

## Phase 2 — Reliability

- [x] **2.1 Fallback chain.** An ordered provider list per model alias. Fail over on timeout, 429 or 5xx; do NOT fail over on 4xx client errors. Use exponential backoff with jitter and per-provider timeouts. The response includes an `x-gateway-provider` header.
  - *Done when:* tests show fallback on 503 and timeout, and no fallback on 400.
- [x] **2.2 Circuit breaker.** Per provider, with closed, open and half-open states and configurable thresholds. State starts in memory behind an interface, so it can move to Redis later.
  - *Done when:* tests show the breaker opening after N failures, skipping the provider, then probing again in half-open.
- [x] **2.3 Streaming.** `stream: true` returns Server-Sent Events in the OpenAI chunk format. Fallback is allowed only before the first chunk is sent.
  - *Done when:* the `openai` client streams successfully, and a test covers failure before vs. after the first chunk.

## Phase 3 — Keys, rate limits, accounting

- [x] **3.1 API keys.** `POST /admin/keys` (protected by an admin token) creates a key. Store only a hash of each key in Postgres. Requests need `Authorization: Bearer <key>`.
  - *Done when:* requests with an invalid key get 401, and keys are never stored in plain text.
- [x] **3.2 Rate limiting.** Per-key requests/minute (sliding window, Redis sorted set or Lua script, atomic) and tokens/day. Return 429 with `Retry-After` and `x-ratelimit-*` headers.
  - *Done when:* tests include a concurrency test showing no over-admission under parallel requests.
- [x] **3.3 Request logging.** A `requests` table with: key_id, alias, provider, model, prompt_tokens, completion_tokens, cost_usd, latency_ms, cache_hit, status and created_at. Write it asynchronously so it adds no request latency.
  - *Done when:* every request (success or failure) produces a row.
- [x] **3.4 Cost accounting + usage API.** A pricing table per model, using the providers' published paid prices; the README notes this is notional cost on free tiers. `GET /v1/usage?from=&to=` returns spend and tokens per day and provider.
  - *Done when:* the usage endpoint matches the sum of logged rows in a test.

## Phase 4 — Semantic cache

- [x] **4.1 Cache write/read.** Embed a normalised form of the prompt (messages + model alias), store the embedding + response + TTL in Redis, and on lookup return the best match above a similarity threshold (default 0.95, configurable). Only `temperature == 0`, non-streaming requests are cached. Hits are marked in the logs and the `x-gateway-cache: hit|miss` header.
  - *Done when:* tests cover an exact repeat (hit), a paraphrase above the threshold (hit), and a different question (miss).
- [x] **4.2 Cache benchmark.** `bench/replay_set.jsonl`: ~500 prompts including paraphrase groups, with labels marking which pairs *should* share an answer. `bench/cache_bench.py` replays it with the cache off/on at several thresholds and reports LLM calls avoided, false hits and missed hits.
  - *Done when:* results are written to `BENCHMARKS.md` with the chosen threshold and why.

## Phase 5 — Performance & observability

- [x] **5.1 Metrics.** `/metrics` (Prometheus): request count by provider and status, fallback count, cache hit ratio, a latency histogram, and circuit-breaker state.
  - *Done when:* `/metrics` exposes all of the above and they move during a test run.
- [x] **5.2 Load test.** `bench/locustfile.py` against the `MockProvider` with fixed 300 ms latency, so the test measures gateway overhead. Step up RPS until errors or latency degrade; record p50/p95/p99 added latency and max sustainable RPS, plus machine specs.
  - *Done when:* results are in `BENCHMARKS.md`, and the resume uses only these numbers.
- [x] **5.3 Profiling pass.** Fix the biggest bottleneck found (e.g. connection pooling, embedding model warm-up) and re-run 5.2.
  - *Done when:* the before/after is recorded in `BENCHMARKS.md`.

## Phase 6 — Public demo

- [x] **6.1 Demo endpoints.** `POST /demo/chat` needs no key, with a per-IP daily limit (e.g. 10) and a global daily cap. `POST /demo/outage` toggles a simulated primary-provider outage scoped to the visitor's session. When quota is exhausted, serve pre-cached example answers with a clear notice.
  - *Done when:* hitting the limits never errors badly and always returns a friendly response.
- [x] **6.2 Frontend — Playground.** A prompt box, example prompts, and a response panel showing provider, cache hit/miss, latency, tokens and cost, plus a "Simulate provider outage" toggle. Include a "waking up the server…" state for cold starts.
  - *Done when:* a visitor can see a cache hit and a failover within 1 minute of landing.
- [x] **6.3 Frontend — Dashboard.** Charts from the usage/log data: requests over time, cache hit rate, fallbacks, spend by provider.
  - *Done when:* the dashboard renders with live data from the deployed backend.
- [ ] **6.4 Deploy.** Backend to Render, with Upstash + Neon wired via secrets; frontend to Vercel. Add CORS, environment-based config, and a health check.
  - *Done when:* the public URLs work from a phone, including after a cold start.
  - Steps:
    - [x] Code: CORS, `/metrics` protection, hosted database/Redis connections, `$PORT`, ONNX embedder, `render.yaml`; checked locally in a 512 MB container.
    - [ ] Commit and push.
    - [ ] Upstash: database in Singapore; copy its URL in the `rediss://` form.
    - [ ] Neon: copy the direct (not pooled) connection string of project `long-sun-97802145`.
    - [ ] Render: create the Blueprint from the repo and enter `DATABASE_URL`, `REDIS_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY` (`CORS_ORIGINS` can wait). Check `/health`, and that Neon now has the `api_keys` and `requests` tables.
    - [ ] Vercel: import the repo with root directory `frontend` and set `VITE_API_BASE` to the Render URL.
    - [ ] Render: set `CORS_ORIGINS` to the Vercel production URL.
    - [ ] Live checks: playground (answer, cache hit, simulated outage), dashboard shows that traffic (closes 6.3's deferred check), the three `DEMO_TRUSTED_PROXY_HOPS` checks in ARCHITECTURE.md, one real API-key request, `/metrics` refuses requests without the token.
    - [ ] Phone test, including after 15+ idle minutes.
    - [ ] Put the live links in the README.
- [ ] **6.5 CI.** GitHub Actions runs ruff + pytest on push; add a README badge.
  - *Done when:* CI is green on main.

## Phase 7 — Presentation

- [ ] **7.1 README.** In this order: pitch → live demo link → demo GIF/video → architecture (Mermaid) → features → benchmarks (from `BENCHMARKS.md`) → design decisions & trade-offs → run locally → limitations.
- [ ] **7.2 Design decisions section.** Cover sliding window vs. token bucket, the threshold choice, no mid-stream fallback, why state is in Redis, and what changes at 100× scale.
- [ ] **7.3 Demo video** (~2 min). Show a normal request → a paraphrase cache hit → the outage toggle and failover → the dashboard.
- [ ] **7.4 Resume bullets.** Write 2 bullets using only measured numbers, plus the GitHub and demo links.
- [ ] **7.5 Interview drill.** Claude plays the interviewer and asks 15–20 questions on this repo; record weak spots in `DEVLOG.md`.

## Stretch (only after Phase 7)

- [ ] Move circuit-breaker state to Redis for multi-instance correctness
- [ ] Per-key model allow-lists and budget alerts
- [ ] Accurate token counting for streamed responses
- [ ] Publish a small Python client SDK
