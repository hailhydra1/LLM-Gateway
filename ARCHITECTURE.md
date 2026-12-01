# Architecture

Living document: describes the code **as it exists now**. `PLAN.md` says what is *planned*; `DEVLOG.md` says what *happened when*. Updated with every feature (see the last section).

_Last updated: 2026-12-01, fixed the outage switch after degraded demo answers; UI screenshots and demo GIF added to the README (nothing is deployed yet)._

**How to read this doc:** sections 1–2 give the big picture and need no background. Section 3 explains the concepts the code relies on. Sections 4–6 follow a request through the system. Sections 7+ are reference material (files, config, tests) to look things up in.

Diagrams are [Mermaid](https://mermaid.js.org/), so they render on GitHub and in VS Code's Markdown preview.

---

## 1. What this project is

Companies and apps that use AI models (ChatGPT-style models from OpenAI, Google Gemini, Groq, ...) hit several practical problems: a provider goes down, one app burns the whole budget, nobody knows who spent what. A **gateway** is a server that sits between your apps and the providers and handles those problems in one place.

This gateway speaks the **OpenAI API format**, which most AI tools and libraries already understand. An app only changes its `base_url` to point at the gateway; nothing else in the app changes.

```mermaid
flowchart LR
    App["Your app<br/>(any OpenAI client)"] -->|"POST /v1/chat/completions<br/>Bearer API key"| GW["LLM Gateway"]
    GW -->|"1st choice"| G["Groq"]
    GW -.->|"fallback if Groq fails"| M["Google Gemini"]
    GW --- DB[("Postgres<br/>API keys + request log")]
    GW --- RD[("Redis<br/>rate limits")]
```

What it does today:

| Capability | Status |
|---|---|
| Accept OpenAI-format requests, return OpenAI-format answers whichever provider answered | done |
| Fail over to a backup provider when the first one errors or is slow | done |
| Stop calling a provider that keeps failing (circuit breaker) | done |
| Streaming answers word-by-word (SSE) | done |
| API keys: only holders of a valid key can use the gateway | done |
| Per-key rate limits: requests/minute and tokens/day (429 + `Retry-After`) | done |
| Log every request (who, provider, tokens, cost, latency, status) without slowing it | done |
| Notional cost per request and `GET /v1/usage` spend report | done |
| Semantic cache: a repeated or paraphrased temperature-0 prompt is answered from Redis without calling a provider | done (threshold 0.95 chosen from the 4.2 benchmark) |
| Prometheus `/metrics`: requests, latency, fallbacks, cache hit ratio, breaker state | done |
| Load test (`bench/locustfile.py`): ~600 RPS sustainable on one worker after the 5.3 fix, results in `BENCHMARKS.md` | done |
| Public demo API: keyless `POST /demo/chat` with daily limits and a per-session simulated outage | done (6.1) |
| Playground website (`frontend/`): prompts, response details, outage switch, guided tour, cold-start banner | done (6.2) |
| Dashboard page: requests over time, cache hit rate, failovers, spend by provider, fed by `GET /demo/stats` | done (6.3) |

---

## 2. Code layout and layering

```
app/
  main.py          builds the app and wires everything together
  config.py        settings read from environment variables / .env
  errors.py        OpenAI-style error responses
  metrics.py       Prometheus counters/histogram/gauges (per-app registry)
  api/             the HTTP endpoints (what the outside world sees)
    chat.py          POST /v1/chat/completions
    admin.py         POST /admin/keys
    usage.py         GET /v1/usage
    health.py        GET /health
    metrics.py       GET /metrics
    demo.py          /demo/chat, /demo/outage, /demo/examples, /demo/stats (public playground, no key)
  auth/            API keys: generate, hash, store, check
  ratelimit/       per-key limits (Redis) and the dependency that enforces them
  cache/           semantic cache: embed the prompt, find a similar stored answer in Redis
  demo/            public-demo state: daily quotas + per-session outage flag (Redis), saved example answers
  requestlog/      one database row per request, written in the background
  accounting/      price table and cost calculation
  db/              database table definitions and connection helpers
  routing/         the "brain": which provider to call, fallback, circuit breaker
  providers/       one adapter per AI provider (Groq, Gemini, Mock)
frontend/          React + Vite + TypeScript playground and dashboard (talks to `/demo/*` only)
bench/             benchmark scripts (`build_replay_set.py`, `cache_bench.py`, `replay_set.jsonl`, `locustfile.py`, `run_load.py`); results in `BENCHMARKS.md`
tests/             automated tests
Dockerfile, docker-compose.yml   run app + Redis + Postgres together
render.yaml        Render Blueprint for the deployed backend
README.md          setup and usage for newcomers
docs/images/       UI screenshots and demo GIF shown in the README (captured from a local run; redo them when the UI changes)
```

Layers only depend downward. This keeps each piece testable alone: for example, `routing` can be tested with fake providers and never touches HTTP.

```mermaid
flowchart TD
    main["main.py<br/>(only place that wires concrete objects)"]
    api["api/<br/>HTTP endpoints"]
    auth["auth/<br/>keys"]
    rl["ratelimit/<br/>limits"]
    db["db/<br/>tables"]
    routing["routing/<br/>fallback + breaker"]
    prov["providers/<br/>Groq, Gemini, Mock"]
    main --> api
    api --> auth
    api --> rl
    rl --> auth
    api --> routing
    auth --> db
    routing --> prov
```

`providers/` and `routing/circuit_breaker.py` import nothing from `api/`.

---

## 3. Concepts you need (short glossary)

**OpenAI-compatible API.** A de-facto standard for talking to chat models: you POST a JSON body with a `model` and a list of `messages` (each with a `role` of `system`, `user` or `assistant`, and `content`), and get back a JSON `choices[0].message.content`. Because so many tools speak it, the gateway can be a drop-in replacement.

**Provider / adapter.** A provider is a company hosting models (Groq, Google). Each has its own request format and error behaviour. An *adapter* (`providers/groq.py`, `providers/gemini.py`) translates between that provider's format and the common OpenAI shape, so the rest of the code never needs to know which provider it talks to. `MockProvider` is a fake one for tests with configurable latency and failures.

**Model alias.** Clients ask for `fast` or `smart`, not a concrete model. The gateway maps an alias to an **ordered chain** of `provider:model` targets, e.g. `fast = groq:openai/gpt-oss-20b, then gemini:gemini-3.5-flash`. Models get renamed and retired often, so changing a model is a config change, not a client change.

**Fallback.** If the first target fails in a way that another provider could fix, try the next one. Which failures count:

| Failure | Try next provider? | Why |
|---|---|---|
| Timeout, network error | yes | provider is slow or unreachable |
| HTTP 429 (rate limited), 5xx (server error) | yes | provider-side problem |
| Other 4xx (e.g. 400 bad request) | **no** | the *request* is wrong; every provider would reject it, so retrying wastes time |

Between attempts the gateway waits a random time that grows with each failure (**exponential backoff with jitter**), so a crowd of clients doesn't all retry at the same instant.

**Circuit breaker.** If a provider fails repeatedly, continuing to call it just makes every request slow. Like an electrical breaker, the gateway "trips" and skips that provider for a while.

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Open: N failures in a row
    Open --> HalfOpen: recovery timeout passes
    HalfOpen --> Closed: probe request succeeds
    HalfOpen --> Open: probe request fails
```

| State | Meaning |
|---|---|
| Closed | Normal operation, calls go through. |
| Open | The provider is skipped immediately, with no waiting. |
| HalfOpen | One test request is let through to see if the provider recovered. |

Defaults: trip after 5 failures, retry after 30 s, 1 probe at a time. State is kept **in memory, per server process** (a Redis version for multiple servers is a stretch goal).

**Streaming / SSE.** With `stream: true` the answer arrives in small pieces as it is generated, using Server-Sent Events: a long-lived HTTP response where each piece is a line `data: {...}` followed by a blank line, ending with `data: [DONE]`. Fallback is only possible *before the first piece is sent*: after that the client already has part of an answer, and switching providers would stitch two different answers together.

**API key and hashing.** A key (`gw-...`) is a password for an app. We never store the key itself: only its **SHA-256 hash** (a one-way fingerprint). To check a request, hash the key it sent and look the hash up. If the database leaks, the attacker gets fingerprints that cannot be turned back into keys. A plain fast hash is fine here because keys are 256 bits of randomness (unguessable), unlike human passwords which need slow salted hashes.

**Sliding-window rate limit.** "At most N requests per minute" can be counted in a fixed clock minute (simple, but allows 2N in a burst straddling the boundary) or in a *sliding* window: always the last 60 seconds. We keep a Redis sorted set per key holding one entry per recent request (score = timestamp), delete entries older than 60 s, and count what is left. Exact, at the cost of storing N small entries per key.

**Atomic (Lua script).** Check-then-add done as separate commands lets two parallel requests both see "9 of 10 used" and both get in. A Lua script runs inside Redis as one uninterruptible step, so the check and the add cannot interleave.

**Request log.** One row per request in the `requests` table: who (key), what was asked (alias), who answered (provider, model), tokens, cost, latency, outcome. It is the source for billing-style reports (`/v1/usage`) and, later, the dashboard. Writing it must never slow down or break a request, so rows go into an in-memory queue and a background task saves them in batches.

**Notional cost.** Both providers are used on free tiers, so nothing is billed. Cost is computed from the paid-tier list price per million tokens (`accounting/pricing.py`) to show what the traffic would cost.

**Embedding and cosine similarity.** An embedding model turns text into a list of numbers (a vector, 384 of them for `all-MiniLM-L6-v2`, which we run with **ONNX Runtime**, a library that only runs already-trained models and so needs much less memory than PyTorch) such that texts with similar meaning get vectors pointing in similar directions. The **cosine similarity** of two vectors is 1.0 when they point the same way and near 0 when unrelated. Our vectors are normalised to length 1, so cosine similarity is just a dot product.

**Semantic cache.** Instead of matching prompts character by character, we embed the prompt and look for a stored prompt whose similarity is at least the **threshold** (default 0.95). "Capital of France?" can then reuse the answer to "What is the capital of France?". Too low a threshold returns answers to different questions (a *false hit*); too high misses real paraphrases (a *missed hit*); 4.2 measures this. Only `temperature == 0` non-streaming requests are cached: at temperature 0 the answer is meant to be deterministic, so reusing one is safe; at higher temperatures callers expect variety.

**Metrics (Prometheus).** Numbers the server keeps about itself (counters that only go up, histograms of durations, gauges that go up and down) and shows as plain text at `/metrics`. A monitoring server (Prometheus) fetches that page every few seconds and stores the history, so you can graph rates ("requests per second") and alert. The gateway only counts; it doesn't store history. A **histogram** keeps counts per latency bucket (`le="0.5"` = requests that took up to 0.5 s) so percentiles can be computed later. A **label** (e.g. `provider="groq"`) splits one metric into separate series.

**Simulated outage (demo).** A visitor can pretend the primary provider is down to watch failover happen. The flag is stored per *session id* (a random string the browser makes up and sends; there are no accounts) in Redis and expires after `DEMO_OUTAGE_TTL_S`. It must never affect anyone else, so it is not applied by switching off the real provider or tripping the real circuit breaker: that one request is run through a throwaway router in which the first provider is a fake that always fails (see section 6, "Public demo").

**Admin token.** A single secret from the `ADMIN_TOKEN` env var, used only to create API keys. It is a different credential from API keys: one cannot be used in place of the other.

**Dependency injection (how tests avoid real services).** `create_app(...)` accepts optional replacements for providers, aliases and the key store. Production passes nothing and gets real ones; tests pass fakes. Likewise the circuit breaker and key store are *interfaces* (abstract classes) with an in-memory version today, which can be swapped for Redis/SQL without touching callers.

**async.** The server handles many requests at once on one thread by "pausing" a request while it waits for network I/O (`await`), so waiting on a slow provider doesn't block others.

---

## 4. Life of a normal request

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as api/chat.py
    participant K as KeyStore (Postgres)
    participant R as FallbackRouter
    participant P as Provider (Groq...)

    C->>A: POST /v1/chat/completions (Bearer key)
    A->>K: look up sha256(key)
    K-->>A: key record (or 401 if unknown / revoked)
    A->>A: rate limit check in Redis (429 if over)
    A->>A: validate JSON body (400 if invalid)
    A->>A: alias "fast" -> chain of targets (404 if unknown)
    A->>R: chat(request, chain)
    loop each target until one succeeds
        R->>R: breaker open? skip it
        R->>P: call with timeout
        P-->>R: answer, or error
    end
    R-->>A: answer + which provider answered
    A-->>C: OpenAI-shaped JSON + header x-gateway-provider
```

Authentication runs first, before the body is even validated, so unauthenticated callers learn nothing about the API's shape.

### What the router does for each target

```mermaid
flowchart TD
    S([Next target in chain]) --> REG{Provider<br/>configured?}
    REG -- no, no API key --> S
    REG -- yes --> BR{Breaker<br/>allows?}
    BR -- open --> S
    BR -- ok --> WAIT["Backoff sleep<br/>(only after an earlier attempt)"]
    WAIT --> CALL["Call provider<br/>with timeout"]
    CALL -- success --> OK["record success<br/>return answer"]
    CALL -- "timeout / 429 / 5xx / network" --> F["record failure"]
    F --> S
    CALL -- "other 4xx" --> H["record success<br/>(provider is fine)<br/>raise error to client now"]
    CALL -- "cancelled" --> REL["release breaker probe slot<br/>re-raise"]
    S -- "chain exhausted" --> END{Why?}
    END -- "all failed" --> E1["last provider error<br/>(502 / 504)"]
    END -- "some skipped by breaker" --> E2["503 providers_unavailable"]
    END -- "none configured" --> E3["503 provider_unavailable"]
```

One attempt per target: there is no retry of the *same* provider, and a `Retry-After` header from a 429 is ignored (known gap).

---

## 5. Streaming requests

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant P1 as Provider 1
    participant P2 as Provider 2

    C->>G: POST (stream: true)
    G->>P1: open stream
    alt fails before first chunk
        P1--xG: error / timeout
        G->>P2: fall back, open stream
        P2-->>G: chunk 1
    else first chunk arrives
        P1-->>G: chunk 1
    end
    G-->>C: data: chunk 1 (headers now sent, committed to this provider)
    P1-->>G: more chunks
    G-->>C: data: ...
    alt stream ends cleanly
        G-->>C: data: [DONE]
    else provider fails mid-stream
        G-->>C: data: {"error": ...} (no [DONE])
    end
```

How the circuit breaker is updated for streams: a stream only counts as healthy once it **finishes**. Finished cleanly → success. Provider error mid-stream → failure if retryable, else success. Client disconnects → no verdict, the half-open probe slot is just released. The timeout applies both to the first chunk and to every gap between chunks.

Why the in-band error: once HTTP headers and some chunks are sent, the status code (200) can no longer change, so the error has to be sent as data inside the stream.

---

## 6. Authentication, API keys and rate limits

```mermaid
flowchart LR
    subgraph Create["Creating a key (once, by an admin)"]
        direction TB
        A1["POST /admin/keys<br/>Bearer ADMIN_TOKEN"] --> A2["generate gw-random key"]
        A2 --> A3["store sha256(key) + first 7 chars"]
        A3 --> A4["201: plaintext key returned<br/>THIS ONE TIME ONLY"]
    end
    subgraph Use["Using a key (every request)"]
        direction TB
        B1["Authorization: Bearer gw-..."] --> B2["sha256(key)"]
        B2 --> B3{"found and<br/>not revoked?"}
        B3 -- yes --> B4["request proceeds<br/>key record saved on request.state"]
        B3 -- no --> B5["401 authentication_error"]
    end
```

The table (`api_keys`): `id`, `name`, `key_hash` (unique, indexed), `prefix` (first chars, so a human can tell keys apart in a list), `created_at`, `revoked_at` (non-null = key disabled).

- `/health` is public. `/metrics` has its own token (see "Metrics").
- A blank `ADMIN_TOKEN` disables the admin API (rejects everything) rather than accepting an empty password.
- The admin check uses a constant-time comparison so response timing can't leak the token.
- Tables are created at startup (`KeyStore.init()` in the app's lifespan hook).

### Rate limiting

Runs right after authentication, before the body is validated or any provider is called.

```mermaid
flowchart TD
    R([Authenticated request]) --> L{"Redis Lua script<br/>(atomic)"}
    L -- "today's tokens >= daily budget" --> T["429 token_quota_exceeded<br/>Retry-After = until UTC midnight"]
    L -- "60 s window already holds N requests" --> Q["429 rate_limit_exceeded<br/>Retry-After = until oldest expires"]
    L -- "room left" --> A["record this request in the window"]
    A --> H["handle request<br/>x-ratelimit-* headers on the response"]
    H --> U["after the answer: add its total_tokens to today's counter"]
    L -. "Redis unreachable" .-> F["fail open: log, let the request through"]
```

- Redis keys: `rl:rpm:<key_id>` (sorted set, 60 s TTL) and `rl:tpd:<key_id>:<YYYYMMDD>` (counter, 2-day TTL).
- A request rejected for tokens does not use up a request slot.
- Limits are the same for every key (`RATE_LIMIT_RPM`, `RATE_LIMIT_TOKENS_PER_DAY`; 0 tokens = unlimited).
- Response headers: `x-ratelimit-limit-requests`, `-remaining-requests`, `-reset-requests`, and the same three with `-tokens` when a token budget is set. A 429 adds `retry-after` (seconds).
- Tokens are added *after* a response, so the request that crosses the budget still succeeds (overshoot of at most one request per parallel caller). Streamed responses count as a request but add no tokens (usage is not captured for streams yet).

---

### Semantic cache

Sits in `chat_completions` after the alias is resolved and before the router is called.

```mermaid
flowchart TD
    R([Chat request]) --> E{"temperature == 0<br/>and not stream<br/>and cache enabled?"}
    E -- no --> P["normal routing<br/>(no x-gateway-cache header)"]
    E -- yes --> V["embed normalised prompt<br/>(worker thread)"]
    V --> S["scan Redis sc:&lt;alias&gt;:*<br/>skip entries with other top_p / max_tokens<br/>best cosine similarity"]
    S -- ">= threshold" --> H["HIT: return stored response<br/>x-gateway-cache: hit<br/>logged cache_hit=true, 0 tokens, $0"]
    S -- "< threshold" --> M["MISS: x-gateway-cache: miss"] --> P2["router calls provider"]
    P2 --> W["store embedding + response<br/>in Redis with TTL"]
    V -. "any cache error" .-> F["log it, behave as not cached<br/>(fail open)"] --> P
```

- Redis entry: key `sc:<alias>:<random id>`, value JSON `{embedding, params, response, provider, model}`, expiry `CACHE_TTL_S` (Redis deletes it, no cleanup code).
- Normalised prompt = every message as `role: content` with whitespace collapsed. The alias is part of the Redis key, so entries never cross aliases.
- A hit returns the stored response unchanged (same `id`/`created` as the original) and reports the *original* provider in `x-gateway-provider`. Rate limiting still applies to hits (a hit is still a request) but a hit adds no tokens to the daily budget.
- The embedding computed for the lookup is reused for the store after a miss, so a miss embeds once.

---

### Request logging and usage

```mermaid
flowchart LR
    REQ["request to<br/>/v1/chat/completions"] --> MW["RequestLogMiddleware<br/>(wraps the whole app)"]
    MW --> APP["auth, rate limit, route"]
    APP -. "route notes provider, model,<br/>tokens, cost on request.state" .-> MW
    MW -- "after the last byte:<br/>queue.put_nowait(entry)" --> Q[("in-memory queue")]
    Q --> W["background writer<br/>batches of up to 100"] --> DB[("Postgres: requests")]
    DB --> U["GET /v1/usage<br/>group by UTC day + provider"]
```

- Logged: every *authenticated* POST to `/v1/chat/completions`, whatever the outcome (200, 400, 404, 429, 502/504...). Not logged: calls with a missing/invalid key (nothing to attach the row to), other endpoints.
- `status` is the HTTP status. Special cases: a stream that fails after its `200` was sent is logged as 502/504; a client that disconnects before the end is logged as 499.
- `latency_ms` runs from request arrival to the last byte sent (for streams, the whole stream).
- Failed requests have no provider/model/cost. Streamed requests record 0 tokens for now (known gap).
- If the queue is full (10 000 entries) new entries are dropped with a warning; if a database write fails the batch is logged and dropped. On shutdown the queue is flushed.
- `GET /v1/usage?from=YYYY-MM-DD&to=YYYY-MM-DD` (inclusive, UTC; default last 30 days) returns the caller's own answered requests grouped by day and provider (`requests`, token counts, `cost_usd`) plus totals, and `"notional": true`. It waits for queued rows to be written first so it never misses a request that just completed. It does not consume rate limit.
- A model with no entry in `PRICES` gets `cost_usd = null` on its row (counted as 0 in the usage sums), not a guess.

---

### Metrics

`GET /metrics` returns Prometheus text for this process. With `METRICS_TOKEN` set it needs `Authorization: Bearer <token>`; without one it is open when `ENVIRONMENT=dev` and answers 404 otherwise. Each app has its own registry (`app.state.metrics`), so tests don't share counts.

| Metric | Type | Labels | Moves when |
|---|---|---|---|
| `gateway_requests_total` | counter | `provider`, `status` | every `POST /v1/chat/completions`, authenticated or not. `provider` is who answered, `cache` for a cache hit, `none` if nobody did (401/404/429/502...) |
| `gateway_request_duration_seconds` | histogram | `provider` | same moments; arrival to last byte (a stream's full duration) |
| `gateway_fallbacks_total` | counter | `from_provider`, `to_provider` | the router moves to the next target after a retryable failure |
| `gateway_cache_lookups_total` | counter | `result=hit\|miss` | each cache lookup (not counted for ineligible requests or failed lookups) |
| `gateway_cache_hit_ratio` | gauge | | computed at scrape: hits / lookups since start; absent before the first lookup |
| `gateway_circuit_breaker_state` | gauge | `provider`, `state` | read from the breaker at scrape time; 1 for the current state, 0 for the others |
| `gateway_demo_requests_total` | counter | `outcome` = live, cache, example or none | each `/demo/chat`: a provider answered / the cache answered / a saved example was served / nothing to show |

Requests and latency are recorded in `RequestLogMiddleware` (it already sees the final status and last byte). Fallbacks come from a callback the router calls (`on_fallback`), so `routing/` doesn't import metrics. Prefer rates in queries, e.g. `rate(gateway_fallbacks_total[5m])`.

---

### Public demo

`/demo/*` is for the playground website: no API key, so abuse is limited by quotas and every failure becomes a friendly answer instead of an error.

```mermaid
flowchart TD
    R(["POST /demo/chat<br/>{prompt, session_id?}"]) --> Q{"Redis Lua script (atomic):<br/>this IP under its daily limit<br/>AND all visitors under the global cap?"}
    Q -- "Redis error" --> D["degraded, reason=unavailable<br/>(no provider is called)"]
    Q -- "IP over limit" --> D2["degraded, reason=ip"]
    Q -- "global cap reached" --> D3["degraded, reason=global"]
    Q -- "admitted (one try used)" --> O{"outage flag set for<br/>this session_id?"}
    O --> C{"semantic cache hit?<br/>(temperature 0)"}
    C -- yes --> H["answer from cache<br/>cache=hit, no tokens, $0"]
    C -- no --> RT{"outage?"}
    RT -- no --> R1["shared router<br/>(real breaker, real fallback)"]
    RT -- yes --> R2["throwaway router:<br/>first provider = always-failing fake,<br/>fresh breaker"]
    R1 --> A["answer + provider + tokens + cost<br/>failed_over_from if not the first provider"]
    R2 --> A
    R1 -. "all providers failed" .-> D4["degraded, reason=providers_down"]
    R2 -. "no provider left" .-> D4
    D --> E["saved example answer if the prompt is one of the examples<br/>otherwise answer=null + notice + example prompts<br/>always HTTP 200"]
    D2 --> E
    D3 --> E
    D4 --> E
```

- **Quota.** Redis keys `demo:ip:<ip>:<YYYYMMDD>` and `demo:global:<YYYYMMDD>` (2-day TTL, UTC days). One Lua script checks both and increments both only if both are under their limits, so parallel requests can't overshoot and a request refused by the global cap doesn't use up the visitor's own tries. A request counts as soon as it is admitted, even if the providers then fail. Cache hits count too (they still cost embedding CPU). If Redis is unreachable the demo fails *closed* (examples only), unlike the API-key limiter which fails open: this endpoint has no key to blame, and the global cap is what protects the free provider quotas.
- **Visitor IP.** The socket address, unless `DEMO_TRUSTED_PROXY_HOPS = N > 0`: then the Nth entry from the *right* of `X-Forwarded-For` (the part the trusted proxy added; anything further left is client-supplied).
- **Outage.** `POST /demo/outage {session_id, enabled}` sets/clears `demo:outage:<session_id>` (TTL `DEMO_OUTAGE_TTL_S`, default 300 s). `/demo/chat` with that `session_id` builds a per-request `FallbackRouter` where the chain's first provider is replaced by a `MockProvider` with `down = True`, with its own fresh breaker. The real providers and the real breaker are never touched, and the fake's failures don't move `gateway_fallbacks_total`. A cache hit is still served during an outage (the cache sits before routing), so a *new* prompt is needed to see the failover.
- **Request shape.** The prompt (max 500 chars) is sent as `temperature: 0`, `max_tokens: DEMO_MAX_TOKENS`, behind a fixed short-answer system message, to alias `DEMO_ALIAS`, so repeats and paraphrases share semantic-cache entries.
- **Response.** `source` (`live` | `example` | `none`), `answer`, `provider`, `model`, `cache` (`hit` | `miss` | null), `latency_ms`, `prompt_tokens`, `completion_tokens`, `cost_usd`, `failed_over_from`, `outage`, `ip_limit`, `ip_remaining`; `outage` is set on degraded answers too; when degraded also `reason` (`ip` | `global` | `providers_down` | `unavailable`), `notice`, and `examples` (only when there is no saved answer).
- **Not logged.** Demo calls bypass `RequestLogMiddleware` (it logs only `/v1/chat/completions`, and rows need an API key), so they are not in the `requests` table or `/v1/usage`. They do show up in `gateway_demo_requests_total` and the cache metrics, and in the dashboard counters below.

#### Dashboard counters (`GET /demo/stats`)

The dashboard needs history (per hour, per day) that survives restarts, which Prometheus metrics don't give and the request log can't (no API key on demo calls). So every admitted `/demo/chat` also adds to small counters in Redis.

```mermaid
flowchart LR
    C["POST /demo/chat<br/>(any outcome after the quota check)"] --> E["DemoEvent: source, provider,<br/>cache hit/miss, tokens, cost,<br/>failed over?, simulated outage?"]
    E -- "best effort: errors logged, never shown" --> H[("Redis hash demo:stats:YYYYMMDD<br/>fields HH:req, HH:live, HH:p:groq ...<br/>TTL 8 days")]
    H --> S["GET /demo/stats?range=24h|7d<br/>sums fields into 24 hourly or 7 UTC-daily buckets<br/>memoised DEMO_STATS_CACHE_S seconds"]
    S --> D["Dashboard page"]
```

- **Fields** (per hour `HH`): `req` (every recorded request), `live` (a provider answered), `cached` (the semantic cache answered), `degraded` (saved example or nothing), `cache_hit` / `cache_miss` (cache lookups), `fb` (real failover) / `fb_sim` (failover caused by a visitor's pretend outage), and per provider `p:<name>` (requests), `t:<name>` (tokens), `c:<name>` (cost in integer nano-dollars so `HINCRBY` can add it). A cache hit is counted under provider `cache` and is never a failover.
- **Privacy.** Only counters. No prompt, answer, IP or session id is stored in these keys.
- **Why one hash per day.** The 24 h view reads 2 keys and the 7 d view reads 7 (one pipelined round trip), instead of 168 hourly keys: Upstash's free tier counts commands. The 15 s in-memory memo (`DEMO_STATS_CACHE_S`, per range, per process) means many open dashboards still cost one read per window.
- **Not recorded:** requests refused because Redis was down (nothing to write to). Requests refused for quota reasons *are* recorded as `degraded`.
- **Response.** `range`, `bucket` (`hour` | `day`), `buckets[]` (oldest first, empty ones included, `start` = UTC start of the hour/day), `providers[]` (requests, tokens, cost, busiest first), `totals` (including `cache_hit_rate`, null before the first lookup), `notional: true`. A Redis failure is a 503 `stats_unavailable` in the usual error envelope.

### Frontend (playground)

A single-page React app in `frontend/`. It only uses the public demo endpoints, so it needs no key and holds no secrets.

```mermaid
flowchart TD
    L(["Page loads"]) --> H["poll GET /health every 3 s<br/>(up to ~30 tries)"]
    H -- "slower than 1.5 s" --> W["banner: Waking up the server…"]
    H -- "answers" --> EX["GET /demo/examples -> chips"]
    H -- "never answers" --> DN["banner: server isn't responding"]
    EX --> U(["visitor sends a prompt / clicks a chip"])
    U --> C["POST /demo/chat {prompt, session_id}"]
    C --> P["response panel: answer, provider,<br/>failed-over-from, cache, latency, tokens, cost,<br/>calls left today"]
    P --> T["checklist ticks: asked / saw cache hit / saw failover"]
    S(["outage switch"]) --> O["POST /demo/outage {session_id, enabled}"]
    O -. "server flag read on the next chat" .-> C
```

- **Session id.** A random id (`crypto.randomUUID`) in `localStorage`, sent with every chat and outage call. It is what ties the outage flag to this browser. If storage is blocked it lasts until the tab closes.
- **Checklist.** Each step ticks when a *response* shows it (`cache == "hit"`; `outage && failed_over_from`), not when a button is clicked, so it can't claim something happened that didn't.
- **Hints.** After a cache miss: a "send the same question again" link. After a hit while the outage is on: an explanation that the cache answered before any provider was asked.
- **Outage switch.** Follows the server's answer (`enabled`), clears itself after `expires_in_s`, and is switched back off locally if a chat response says `outage: false`.
- **Cold start.** The "waking up" banner appears only if `/health` is slower than 1.5 s, so a warm server shows no flash. Chat requests themselves time out after 60 s.
- **Dev vs deployed.** In dev, Vite proxies `/demo` and `/health` to `GATEWAY_URL` (default `http://localhost:8000`), so no CORS is needed. A deployed build calls `VITE_API_BASE` directly (fixed at build time), so the backend must list the site in `CORS_ORIGINS` (see "Deployment").
- **Files.** `src/api.ts` (fetch wrapper, types, `waitForServer`, `getStats`), `src/session.ts`, `src/format.ts`, `src/App.tsx` (playground state and flow), `src/Shell.tsx` (tabs), `src/dashboardData.ts` (stats -> chart rows), `src/components/` (`Steps`, `OutageToggle`, `ResponsePanel`, `Dashboard`), `src/styles.css` (light/dark via CSS variables).

### Frontend (dashboard)

`Shell.tsx` shows a Playground / Dashboard tab bar; the page is chosen by the URL hash (`#/dashboard`), so the dashboard is linkable. Both pages stay mounted (switching tabs keeps the playground's answer and outage switch). The dashboard is loaded with `React.lazy`, so the charting library (Recharts, most of the bundle) is only downloaded when the tab is first opened.

- **Data.** `Dashboard` calls `GET /demo/stats?range=` when shown, again every 30 s while the tab is visible, and every 5 s after a failure (so a sleeping free-tier server shows a "waking up" banner and recovers by itself). Nothing is fetched while the tab is hidden.
- **Content.** Four tiles (requests, cache hit rate, failovers with "+ N simulated", notional spend) and four charts: requests over time (stacked: provider / cache / saved example), cache hit rate (line; gaps where nothing was looked up), failovers (stacked: real / simulated), spend by provider (ranked bars; `cache` omitted, it costs $0). An empty window shows a message instead of empty charts. A "View the data as a table" section repeats the numbers as text.
- **Time.** 24-hour view: hourly buckets, labels in the viewer's local time (so in half-hour time zones they read `:30`). 7-day view: UTC days, labelled as such.
- **Colours.** Categorical slots 1-3 of the data-viz palette (blue, orange, aqua) as CSS variables `--series-1..3`, with their own dark-mode steps; checked with the palette validator in both modes (all-pairs pass). Aqua on the light surface is 2.74:1, so the table view and legend are the relief. Legend text uses the normal text colour. Bar animation is off (the page refreshes itself).
- **Gotcha.** Recharts finds `XAxis`/`YAxis` by element type, so they must not be wrapped in components of our own (the axis silently disappears); `Dashboard.tsx` builds them with plain functions/constants.

---

### Deployment

Planned layout (feature 6.4). The code and config are ready; **nothing is deployed yet**.

```mermaid
flowchart LR
    B["Browser"] -->|"static files"| V["Vercel<br/>frontend/"]
    B -->|"/demo/*, /health<br/>(CORS)"| R["Render free web service<br/>Docker, Singapore"]
    R -->|"TLS"| N[("Neon Postgres<br/>keys + request log")]
    R -->|"rediss://"| U[("Upstash Redis<br/>limits, cache, demo")]
    R --> P["Groq / Gemini"]
```

**CORS.** Browsers block a page from one origin (scheme + host) from reading answers from another unless the server says that origin is allowed. `CORS_ORIGINS` lists the allowed ones; blank adds no CORS headers at all. The middleware is added last so it wraps everything, including error responses. It is a browser rule, not access control: `curl` ignores it.

- **Image.** `Dockerfile` installs the app, downloads the pinned model files into `/opt/model` at build time (no download on a cold start), runs as a non-root user, listens on `$PORT` (default 8000) and sets `ENVIRONMENT=production`. `docker-compose.yml` sets it back to `dev`.
- **`render.yaml`.** Free plan, health check `/health` (touches neither database nor Redis), secrets marked `sync: false` so they are typed into Render's dashboard. `ADMIN_TOKEN` and `METRICS_TOKEN` are generated by Render.
- **`DATABASE_URL`.** Paste Neon's string as given; `normalise_database_url` adapts it. Use the direct connection (host without `-pooler`).
- **`REDIS_URL`.** Must start with `rediss://` (two s: TLS) for Upstash.
- **Sleeping services.** Render free sleeps after 15 idle minutes (about a minute to wake), and Neon suspends too. `pool_pre_ping` replaces dead database connections; the Redis client pings connections idle for over 30 s and gives up after 5 s.
- **Visitor IP.** `DEMO_TRUSTED_PROXY_HOPS=1` is a starting guess that must be checked on the live service: (1) two demo chats from one machine lower `ip_remaining` by one each; (2) adding a made-up `X-Forwarded-For` header does not reset it; (3) a phone on mobile data starts from the full allowance. If 1 or 3 fails, raise the number; if 2 fails, lower it.

---

## 7. Error reference

All errors use OpenAI's envelope `{"error": {"message", "type", "param", "code"}}`, so official OpenAI clients parse them correctly.

| Situation | HTTP | `error.code` |
|---|---|---|
| Over requests-per-minute limit | 429 | `rate_limit_exceeded` (+ `retry-after`) |
| Over daily token budget | 429 | `token_quota_exceeded` (+ `retry-after`) |
| Missing / malformed `Authorization` header | 401 | `missing_api_key` |
| Unknown or revoked API key | 401 | `invalid_api_key` |
| Bad admin token (or admin API disabled) | 401 | `invalid_admin_token` |
| `/metrics` with a missing or wrong `METRICS_TOKEN` | 401 | `invalid_metrics_token` |
| `/metrics` outside dev with no `METRICS_TOKEN` set | 404 | `not_found` |
| Bad body / missing field | 400 | `invalid_request` |
| Unknown model alias | 404 | `model_not_found` |
| No provider in the chain is configured | 503 | `provider_unavailable` |
| All configured providers have open breakers | 503 | `providers_unavailable` |
| Upstream rejected the request (4xx, not 429) | upstream's status | `upstream_rejected` |
| Upstream timed out (all targets) | 504 | `upstream_failure` |
| Upstream 429 / 5xx / network (all targets) | 502 | `upstream_failure` |
| Failure after streaming began | (200 already sent) in-band event | `upstream_timeout` / `upstream_failure` |

`/demo/*` is the exception: it returns 200 with a `notice` for limits and provider failures (see section 6, "Public demo"); only a malformed body (empty or >500-char prompt, bad `session_id`) is a 400 in the usual envelope.

---

## 8. File and symbol reference

### `app/main.py`
- `build_key_store(settings)`: default `SqlKeyStore` on `database_url`, wrapped in `CachingKeyStore` unless `KEY_CACHE_TTL_S=0` (the DB engine connects lazily, so building it needs no running database). Tests replace this in `tests/conftest.py`.
- `build_request_log_store(settings)`: default `SqlRequestLogStore` (its own engine on `database_url`). Replaced in tests.
- `build_rate_limiter(settings)`: default `RedisRateLimiter` on `redis_url` (connects lazily). Tests replace it in `tests/conftest.py`.
- `build_demo_store(settings)`: `DemoStore` on `redis_url`. Replaced in tests.
- `create_app(settings, providers, aliases, key_store, rate_limiter, request_log_store, cache, demo_store)`: builds the FastAPI app, stores shared objects on `app.state`, installs error handlers, adds `CORSMiddleware` when `CORS_ORIGINS` is set, mounts routers `health`, `metrics`, `chat`, `usage`, `admin`, `demo`. A lifespan hook calls `key_store.init()`. Parameters exist so tests can inject fakes. (httpx's `ASGITransport` doesn't run the lifespan hook, so tests with a SQL store call `init()` themselves.)
- `app`: the module-level instance uvicorn runs.

### `app/config.py`
`Settings` (pydantic-settings; values come from env vars or `.env`) and `get_settings()` (cached singleton). See section 9 for fields.

### `app/errors.py`
- `GatewayError(status_code, message, type_, code, headers)`: raise this anywhere to return an OpenAI-style error (optional extra response headers, e.g. `retry-after`).
- `error_body(...)`: builds the envelope. `install_error_handlers(app)`: registers handlers for `GatewayError` and request-validation errors (→ 400).

### `app/api/`
- `chat.py`: `chat_completions` route (also fills `request.state.log_fields` for the request log) (JSON or SSE); `_translate_errors` turns routing/provider exceptions into `GatewayError`; `_events` produces the SSE text stream; `_chunk_json` drops null fields like OpenAI does. The whole router requires an API key.
- `admin.py`: `create_key` (`POST /admin/keys`, 201). Whole router requires the admin token.
- `usage.py`: `GET /v1/usage` (own key only; response models `UsageResponse`, `UsageDay`, `UsageTotals`).
- `health.py`: `GET /health` → `{"status": "ok"}`.
- `metrics.py`: `GET /metrics` (hidden from the OpenAPI schema).
- `demo.py`: `demo_chat` (`POST /demo/chat`), `demo_outage` (`POST /demo/outage`), `examples` (`GET /demo/examples`), `demo_stats` (`GET /demo/stats`, memoised on `app.state.demo_stats_cache`); `_live` (cache lookup, routing, cache store), `_degraded` (the friendly fallback answer), `_record` (best-effort dashboard counters), `_outage_router` (per-request router with a down first provider), `client_ip` (X-Forwarded-For handling); models `DemoChatRequest/Response`, `OutageRequest/Response`.

### `app/metrics.py`
`Metrics` (owns a `CollectorRegistry`; `observe_request(provider, status, seconds)`, `fallback(from, to)`, `cache_lookup(hit)`, `demo_request(outcome)`, `register_breaker(breaker, providers)`), plus two scrape-time collectors: `_BreakerCollector` (one-hot state per provider) and `_CacheRatioCollector`.

### `bench/` (load test)
- `locustfile.py`: `ChatUser`, a Locust `FastHttpUser` sending one chat request per second (`constant_throughput(1)`, so N users = N RPS) with a random start offset so users don't fire in lockstep. Needs `GATEWAY_API_KEY`.
- `run_load.py`: runs the locustfile headless once per RPS step, reads Locust's CSV, prints a Markdown table (achieved RPS, failures, p50/p95/p99 *added* latency = measured − upstream delay). Needs a running gateway with `MOCK_LATENCY_S=0.3`, cache off, high rate limit.

### `app/demo/`
- `store.py`: `DemoStore` (Redis): `acquire(ip)` -> `QuotaResult` (the Lua script above), `set_outage(session_id, enabled)`, `outage_active(session_id)`, `record(DemoEvent)` (adds to the hourly counters), `stats(buckets, bucket_hours)` -> `Stats` (reads the day hashes and sums them into buckets; `now` is injectable for tests). Dataclasses `DemoEvent`, `StatsBucket`, `ProviderStats`, `Stats`.
- `examples.py`: `EXAMPLES` (prompt + saved answer), `find_example(prompt)` (match ignoring case, spacing, trailing `?.!`).

### `app/auth/`
- `keys.py`: `generate_key()` (`gw-` + 256 random bits, URL-safe), `hash_key()` (SHA-256 hex).
- `store.py`: `KeyStore` (interface: `init`, `add`, `lookup`), `SqlKeyStore` (SQLAlchemy async), `CachingKeyStore` (wraps another store: found keys cached in memory for `KEY_CACHE_TTL_S`, concurrent misses share one DB call, unknown keys never cached, max 10 000 entries), `InMemoryKeyStore` (tests), `KeyRecord` (id, name, prefix, created_at).
- `deps.py`: FastAPI dependencies `require_api_key`, `require_admin` and `require_metrics_access`, plus bearer-header parsing.

### `app/db/`
- `models.py`: `Base`, `ApiKey` table, `RequestLog` table (`requests`).
- `session.py`: `make_session_factory(url)` (with `pool_pre_ping`), `normalise_database_url(url)` (turns `postgres://` / `postgresql://` into the asyncpg driver, `sslmode` into `ssl`, drops `channel_binding`), `create_tables(engine)`.

### `app/cache/`
- `embedder.py`: `Embedder` interface (`embed(text)` → unit-length float32 numpy vector); `OnnxEmbedder` runs `all-MiniLM-L6-v2` with ONNX Runtime (tokenise, cut at 256 tokens, run, `mean_pool`, normalise), loads it once on first use (not at import, guarded by a lock) with one thread and no memory arena, and encodes in `asyncio.to_thread` so the event loop stays free.
- `model_files.py`: the model name, pinned revision and file names; `fetch(local_dir)` downloads them. `python -m app.cache.model_files <dir>` is used by the Dockerfile.
- `semantic.py`: `cacheable(req)` (temperature exactly 0, not streaming), `normalise(req)`, `SemanticCache` (`lookup(alias, req)` → `CacheLookup(hit, vector)`; `store(...)`), `CacheHit` (response, provider, model, similarity).

### `app/requestlog/`
- `store.py`: `RequestEntry` (one row's data), `UsageRow`, `RequestLogStore` (interface: `init`, `add_many`, `usage`), `SqlRequestLogStore`, `InMemoryRequestLogStore` (tests; also has the same `usage` maths in Python).
- `writer.py`: `AsyncRequestLogger` (`record` = non-blocking enqueue, lazily starts the worker task; `flush` waits for the queue to drain; `close` flushes and stops the worker).
- `middleware.py`: `RequestLogMiddleware` (also reports to `Metrics`), a pure ASGI middleware (not `BaseHTTPMiddleware`, which would hide streaming completion). Wraps `send` to learn the status and when the last body chunk went out.

### `app/accounting/`
- `pricing.py`: `PRICES` table keyed by `(provider, model)`, `cost_usd(...)`. Prices come from third-party trackers and need checking against the providers' pages.

### `app/ratelimit/`
- `limiter.py`: `RateLimiter` interface (`check`, `record_tokens`); `RedisRateLimiter` runs the Lua script `_CHECK_LUA` (token check, trim window, count, admit or report wait) and returns a `RateLimitResult`; `build_redis(url)` (health check on idle connections, 5 s connect and read timeouts; used by all three Redis clients).
- `deps.py`: `enforce_rate_limit` (FastAPI dependency after `require_api_key`; raises the 429, sets headers, fails open on Redis errors), `record_token_usage`, `rate_limit_headers`.

### `app/providers/`
- `base.py`: OpenAI-shaped data models (`ChatRequest`, `ChatResponse`, `ChatChunk`, ...; only text messages and `temperature / top_p / max_tokens / stream` supported), `ProviderError` (with `.retryable`), and the `Provider` interface (`chat`, `stream`, `name`).
- `groq.py`: `GroqProvider`; Groq already speaks the OpenAI format, so this is nearly a pass-through. Maps httpx timeouts/transport errors/non-200 to `ProviderError`.
- `gemini.py`: `GeminiProvider`; real translation work (`assistant` → `model` role, `systemInstruction`, `generationConfig`, finish reasons `STOP/MAX_TOKENS/SAFETY/RECITATION` → OpenAI values, token usage from `usageMetadata`; synthesises `id` and `created`).
- `mock.py`: `MockProvider(latency_s, failure_rate, failure_status, reply, seed)`; has a `down` switch (hard outage) and a `calls` counter. Used by tests, later the load test and demo outage button.
- `registry.py`: `build_providers(settings)`; always registers `mock`, registers `groq` / `gemini` only if their API key is set. A missing provider is silently skipped by the router.

### `app/routing/`
- `aliases.py`: `Target(provider, model)`, `parse_aliases(spec)` (format `alias=prov:model|prov2:model2,alias2=...`; blank = defaults; malformed = app refuses to start), `resolve(alias, aliases)`.
- `fallback.py`: `FallbackRouter` with `chat()` → `RouteResult(response, target, attempts)` and `stream()` → `StreamResult(chunks, target, attempts)`. Internals: `_route` (shared loop from the flowchart), `_chat_once` / `_first_chunk` / `_next` (apply timeouts), `_backoff` (full jitter: random between 0 and `min(max, base × 2^(n-1))`), `_relay` (stream wrapper doing breaker bookkeeping). `sleep` and `rng` are injectable so tests are deterministic. Optional `on_fallback(failed, next)` callback fired before each fallback attempt. Also defines `NoProviderAvailable` and `AllCircuitsOpen`.
- `circuit_breaker.py`: `CircuitBreaker` interface (`allow`, `record_success`, `record_failure`, `release`, `state`) and `InMemoryCircuitBreaker` (counts *consecutive* failures per provider; open → half-open is evaluated lazily when asked; a late success arriving from before the trip cannot close an open breaker; no locks needed because all methods are synchronous and so atomic on the event loop).

---

## 9. Configuration

Set via environment variables or a `.env` file (see `.env.example`).

| Env var | Default | Used by |
|---|---|---|
| `GROQ_API_KEY`, `GEMINI_API_KEY` | empty (provider disabled) | `registry` |
| `MODEL_ALIASES` | blank = built-in `fast`, `smart` | `aliases` |
| `PROVIDER_TIMEOUT_S` | 30 | `FallbackRouter` |
| `BACKOFF_BASE_S` / `BACKOFF_MAX_S` | 0.2 / 2.0 | `FallbackRouter` |
| `BREAKER_FAILURE_THRESHOLD` / `_RECOVERY_TIMEOUT_S` / `_HALF_OPEN_MAX_CALLS` | 5 / 30 / 1 | circuit breaker |
| `DATABASE_URL` | local Postgres (asyncpg) | `SqlKeyStore` (tests use sqlite) |
| `ADMIN_TOKEN` | blank = admin API disabled | `require_admin` |
| `KEY_CACHE_TTL_S` | 30 | seconds a valid API key is cached in memory (0 = off); a revoked key works this long |
| `REDIS_URL` | local Redis | rate limiter |
| `RATE_LIMIT_RPM` | 60 | requests per minute per API key |
| `RATE_LIMIT_TOKENS_PER_DAY` | 0 (unlimited) | tokens per UTC day per API key |
| `CACHE_ENABLED` | true | semantic cache on/off |
| `CACHE_SIMILARITY_THRESHOLD` | 0.95 | minimum cosine similarity for a hit |
| `CACHE_TTL_S` | 3600 | lifetime of a cache entry |
| `MOCK_LATENCY_S` | 0 | fixed delay of the built-in `mock` provider (load tests use 0.3) |
| `DEMO_IP_DAILY_LIMIT` | 10 | live `/demo/chat` requests per IP per UTC day |
| `DEMO_GLOBAL_DAILY_CAP` | 200 | live `/demo/chat` requests across all visitors per UTC day |
| `DEMO_ALIAS` | `fast` | model alias the demo uses (`mock` works without provider keys) |
| `DEMO_MAX_TOKENS` | 1024 | `max_tokens` sent for demo prompts |
| `DEMO_OUTAGE_TTL_S` | 300 | a simulated outage switches itself off after this long |
| `DEMO_TRUSTED_PROXY_HOPS` | 0 | proxies in front of the app; N > 0 reads the visitor IP from the Nth-from-right `X-Forwarded-For` entry |
| `DEMO_STATS_CACHE_S` | 15 | seconds `GET /demo/stats` reuses its answer (0 = never) |
| `ENVIRONMENT` | `dev` (the Docker image sets `production`) | whether `/metrics` is open without a token |
| `METRICS_TOKEN` | blank | bearer token for `/metrics` |
| `CORS_ORIGINS` | blank = no CORS headers | comma-separated browser origins allowed to call the API |
| `EMBEDDING_MODEL_DIR` | blank (the Docker image sets `/opt/model`) | folder with the model files; blank = download on first use |
| `PORT` | 8000 | port the Docker image listens on (read by its start command, not by `Settings`) |

Model names change often. Defaults were verified 2026-10-16 (`fast` = Groq `openai/gpt-oss-20b`, `smart` = `gemini-3.5-flash`); if you see 404s, check the providers' `/models` endpoints.

---

## 10. Tests

Run inside the project's `.venv`: `pytest` and `ruff check .` (202 tests at last update); frontend: `cd frontend && npm test` (29 vitest tests) and `npm run build` (type-check + bundle). Provider HTTP calls are faked with `respx`; end-to-end tests use the official `openai` Python client against the in-process app.

| File | Covers |
|---|---|
| `test_health.py` | `/health`, settings override |
| `test_aliases.py` | alias parsing, defaults, malformed input |
| `test_providers.py` | Groq/Gemini request and response mapping, error mapping, SSE parsing, Mock behaviour |
| `test_chat_completions.py` | end-to-end with the `openai` client; 400/404/502/503/504; fallback header |
| `test_fallback.py` | fallback policy, backoff, timeouts, skipping unconfigured providers |
| `test_circuit_breaker.py` | state machine with a fake clock, router integration, probe-slot release |
| `test_streaming.py` | SSE framing, fallback before first chunk, mid-stream failure, breaker accounting |
| `test_auth.py` | key creation, all 401 cases, hash-only storage (sqlite), revoked key, admin vs API token separation |
| `test_ratelimit.py` | 429 + headers, per-key isolation, streaming, sliding window, parallel no-over-admission (50 HTTP / 200 direct), token budget and accounting, fail-open |
| `test_auth.py` also covers `CachingKeyStore`: TTL expiry, unknown keys not cached, concurrent lookups share one call, errors not cached, size bound |
| `test_requestlog.py` | a row for each outcome (200/400/404/429/502, streams, mid-stream failure), unauthenticated not logged, slow/broken database doesn't affect requests, full queue, batching, SQL round trip |
| `test_usage.py` | cost maths, unknown-model cost, usage endpoint totals equal the sum of logged rows (sqlite), date range, key isolation, SQL vs in-memory agreement, validation |
| `test_cache.py` | exact repeat = hit (provider called once), paraphrase above threshold = hit, different question = miss, threshold decides, only temp-0 non-stream cached, no crossing aliases/params, TTL set, hit logged with `cache_hit` and no spend, broken cache fails open. Uses a fake embedder with hand-placed vectors, not the real model |
| `test_metrics.py` | request count/latency by provider+status, unauthenticated counted, fallback counter, breaker state moves closed→open, cache hit/miss/ratio, ratio absent before any lookup, apps don't share registries |
| `test_cache.py` also covers the startup warm-up: the embedder is called once in the background when the app starts, and a failing warm-up doesn't stop startup |
| `test_demo.py` | live answer details, cache hit/paraphrase without provider calls, per-IP limit -> saved example, no-example prompt -> notice + examples, global cap across IPs, global refusal keeps the visitor's allowance, parallel acquires never exceed limits (Lua), counter TTL, `X-Forwarded-For` ignored / right-most trusted, Redis down -> examples without provider calls, all providers down -> friendly 200, malformed bodies -> 400, outage affects only its session and never touches the real provider or breaker, outage TTL / switch-off / no fallback target / cache hit still served / broken store, degraded answers (quota used up, providers down) still report the outage, examples endpoint, demo metric |
| `test_demo.py` also covers the dashboard stats | empty stats have full bucket sets, live/cache/degraded counts, cache hit rate, per-provider requests and spend, real vs simulated failovers, a failing stats write never reaches the visitor, a failing read is a 503 envelope, the memo window, unknown range -> 400, hour/day bucketing and the 24 h boundary (injected clock), keys expire and hold only counters |
| `test_deploy.py` | CORS allowed / refused / off / present on errors, `/metrics` access in dev and production, hosted database URL rewriting, `pool_pre_ping`, Redis TLS and timeouts, `mean_pool`. The ONNX model itself is not run by the tests |
| `conftest.py` | every app built without explicit stores gets an in-memory key store accepting `test-key`, an in-memory request log, a `fakeredis`-backed limiter (runs the real Lua script), and a `fakeredis`-backed demo store |

---

## 11. Known gaps

- Streamed responses don't capture token usage, so they log 0 tokens/no cost and add nothing to the daily token budget.
- Prices in `accounting/pricing.py` are from third-party trackers (unverified against the providers' pages) and only cover the three default models.
- `/v1/usage` shows only the caller's own key; there is no admin view across keys. Day grouping on Postgres follows the DB session time zone (UTC in the compose setup).
- The request log has no retention/cleanup and is only exercised against sqlite in tests, not a real Postgres.
- No SSE keep-alive comments while waiting on a slow first token.
- Circuit-breaker state is per process; several server instances would each have their own.
- Metrics are per process and reset on restart. Rate limits are global defaults, not configurable per key. The Lua script has only been run against `fakeredis`, not a real Redis server.
- Tables come from `create_all` at startup; no Alembic migrations. No endpoints to list or revoke keys (`revoked_at` is honoured but only settable directly in the DB).
- API keys are cached in memory for `KEY_CACHE_TTL_S`: a revoked key keeps working for up to that long (per process; there is no revoke endpoint yet). Unknown keys are not cached, so a flood of bad keys reaches the database.
- Semantic cache: tests use a fake embedder, but `bench/cache_bench.py` runs the real MiniLM model; lookup scans every entry of the alias (O(n), fine for hundreds, not millions); entries are shared across API keys (one key can receive an answer first generated for another); a multi-turn conversation is embedded as one string (MiniLM truncates long input); 0.95 was picked from the 4.2 benchmark on a hand-made prompt set, not real traffic (it saves only ~17% of calls there; many paraphrases score 0.80-0.93); the model is now loaded by a background task at startup, but a request arriving in the first seconds still waits for it (it took ~14 s on the dev laptop); the ONNX embedder matched the old PyTorch one on all replay prompts (a one-off check on 2026-12-01; PyTorch is no longer a dependency, so tests don't repeat it).
- Load test: 5.3 found the per-request key lookup in Postgres (85 ms mean at 200 RPS) was the main delay; caching it raised sustainable load from ~400 to ~600 RPS. Added latency at low RPS is still ~20 ms, with the two Redis calls per request (rate-limit check, token recording) as the next suspects. Load numbers come from one laptop with all components sharing the CPU.
- Gemini's `completion_tokens` excludes its hidden thinking tokens although `total_tokens` includes them (e.g. 7 completion vs 245 thought tokens), so notional cost for Gemini is under-counted. `max_tokens` also applies to thinking + answer together: a small cap truncates Gemini answers (why `DEMO_MAX_TOKENS` is 1024).
- Frontend: tested with jsdom (which draws no charts, so tests check numbers and tables, not pixels). The dashboard was looked at once in headless Edge (light and dark, 500 px wide) against a throwaway server with *synthetic* stats; the playground and dashboard were also run in headless Edge against a local stack with real provider calls (2026-12-01, for the README images); neither page has been tried on a real phone. In headless Edge, full-page screenshots draw the charts squashed; a tall viewport shows them correctly. The dashboard's "works with live deployed data" check is part of 6.4.
- No same-provider retry; `Retry-After` on 429 is ignored.
- Deployment: not done yet. The image was run locally on 2026-12-01 limited to 512 MB and 0.1 CPU against plain local Postgres and Redis (mock provider): it stayed within memory, but the first request waited about 12 s for the model to load. TLS to Neon and Upstash, `render.yaml` and the proxy-hop setting have not been tried for real.
- Demo: the quota Lua script was run against a real Redis once (manual run, 2026-10-27) but the automated tests use `fakeredis`. `/demo/*` is unauthenticated and the outage toggle isn't rate limited (each toggle is one small key that expires after the TTL). Demo calls are not in the request log; the dashboard reads separate Redis counters instead (see "Dashboard counters"). Those counters cover demo traffic only (not API-key traffic), `GET /demo/stats` is unauthenticated, and hourly chart labels read `:30` in half-hour time zones. Saved answers match only the exact example prompts (not paraphrases). A try is spent even when the providers then fail. Counters are per UTC day. If `DEMO_TRUSTED_PROXY_HOPS` is wrong behind a proxy, every visitor shares one IP (or can spoof theirs).

---

## 12. Maintaining this doc

When a feature is completed or the structure changes, update in the same change: the relevant diagram(s), error table (§7), file reference (§8), config (§9), tests (§10), gaps (§11), and the "Last updated" line. Describe what the code does now, not what is planned. Prefer a diagram over a paragraph for any flow, and define any new concept in §3 the first time it appears.
