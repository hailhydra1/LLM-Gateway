# Architecture

Living document: describes the code **as it exists now**. `PLAN.md` says what is *planned*; `DEVLOG.md` says what *happened when*. Updated with every feature (see the last section).

_Last updated: 2026-10-16, after feature 3.1 (API keys)._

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
    GW --- DB[("Postgres<br/>API keys")]
```

What it does today:

| Capability | Status |
|---|---|
| Accept OpenAI-format requests, return OpenAI-format answers whichever provider answered | done |
| Fail over to a backup provider when the first one errors or is slow | done |
| Stop calling a provider that keeps failing (circuit breaker) | done |
| Streaming answers word-by-word (SSE) | done |
| API keys: only holders of a valid key can use the gateway | done |
| Rate limiting, usage/cost logging, semantic cache, metrics, demo website | planned (`PLAN.md`) |

---

## 2. Code layout and layering

```
app/
  main.py          builds the app and wires everything together
  config.py        settings read from environment variables / .env
  errors.py        OpenAI-style error responses
  api/             the HTTP endpoints (what the outside world sees)
    chat.py          POST /v1/chat/completions
    admin.py         POST /admin/keys
    health.py        GET /health
  auth/            API keys: generate, hash, store, check
  db/              database table definitions and connection helpers
  routing/         the "brain": which provider to call, fallback, circuit breaker
  providers/       one adapter per AI provider (Groq, Gemini, Mock)
tests/             automated tests
Dockerfile, docker-compose.yml   run app + Redis + Postgres together
```

Layers only depend downward. This keeps each piece testable alone: for example, `routing` can be tested with fake providers and never touches HTTP.

```mermaid
flowchart TD
    main["main.py<br/>(only place that wires concrete objects)"]
    api["api/<br/>HTTP endpoints"]
    auth["auth/<br/>keys"]
    db["db/<br/>tables"]
    routing["routing/<br/>fallback + breaker"]
    prov["providers/<br/>Groq, Gemini, Mock"]
    main --> api
    api --> auth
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

## 6. Authentication and API keys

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

- `/health` is public.
- A blank `ADMIN_TOKEN` disables the admin API (rejects everything) rather than accepting an empty password.
- The admin check uses a constant-time comparison so response timing can't leak the token.
- Tables are created at startup (`KeyStore.init()` in the app's lifespan hook).

---

## 7. Error reference

All errors use OpenAI's envelope `{"error": {"message", "type", "param", "code"}}`, so official OpenAI clients parse them correctly.

| Situation | HTTP | `error.code` |
|---|---|---|
| Missing / malformed `Authorization` header | 401 | `missing_api_key` |
| Unknown or revoked API key | 401 | `invalid_api_key` |
| Bad admin token (or admin API disabled) | 401 | `invalid_admin_token` |
| Bad body / missing field | 400 | `invalid_request` |
| Unknown model alias | 404 | `model_not_found` |
| No provider in the chain is configured | 503 | `provider_unavailable` |
| All configured providers have open breakers | 503 | `providers_unavailable` |
| Upstream rejected the request (4xx, not 429) | upstream's status | `upstream_rejected` |
| Upstream timed out (all targets) | 504 | `upstream_failure` |
| Upstream 429 / 5xx / network (all targets) | 502 | `upstream_failure` |
| Failure after streaming began | (200 already sent) in-band event | `upstream_timeout` / `upstream_failure` |

---

## 8. File and symbol reference

### `app/main.py`
- `build_key_store(settings)`: default `SqlKeyStore` on `database_url` (the DB engine connects lazily, so building it needs no running database). Tests replace this in `tests/conftest.py`.
- `create_app(settings, providers, aliases, key_store)`: builds the FastAPI app, stores shared objects on `app.state`, installs error handlers, mounts routers `health`, `chat`, `admin`. A lifespan hook calls `key_store.init()`. Parameters exist so tests can inject fakes. (httpx's `ASGITransport` doesn't run the lifespan hook, so tests with a SQL store call `init()` themselves.)
- `app`: the module-level instance uvicorn runs.

### `app/config.py`
`Settings` (pydantic-settings; values come from env vars or `.env`) and `get_settings()` (cached singleton). See section 9 for fields.

### `app/errors.py`
- `GatewayError(status_code, message, type_, code)`: raise this anywhere to return an OpenAI-style error.
- `error_body(...)`: builds the envelope. `install_error_handlers(app)`: registers handlers for `GatewayError` and request-validation errors (→ 400).

### `app/api/`
- `chat.py`: `chat_completions` route (JSON or SSE); `_translate_errors` turns routing/provider exceptions into `GatewayError`; `_events` produces the SSE text stream; `_chunk_json` drops null fields like OpenAI does. The whole router requires an API key.
- `admin.py`: `create_key` (`POST /admin/keys`, 201). Whole router requires the admin token.
- `health.py`: `GET /health` → `{"status": "ok"}`.

### `app/auth/`
- `keys.py`: `generate_key()` (`gw-` + 256 random bits, URL-safe), `hash_key()` (SHA-256 hex).
- `store.py`: `KeyStore` (interface: `init`, `add`, `lookup`), `SqlKeyStore` (SQLAlchemy async), `InMemoryKeyStore` (tests), `KeyRecord` (id, name, prefix, created_at).
- `deps.py`: FastAPI dependencies `require_api_key` and `require_admin`, plus bearer-header parsing.

### `app/db/`
- `models.py`: `Base`, `ApiKey` table.
- `session.py`: `make_session_factory(url)`, `create_tables(engine)`.

### `app/providers/`
- `base.py`: OpenAI-shaped data models (`ChatRequest`, `ChatResponse`, `ChatChunk`, ...; only text messages and `temperature / top_p / max_tokens / stream` supported), `ProviderError` (with `.retryable`), and the `Provider` interface (`chat`, `stream`, `name`).
- `groq.py`: `GroqProvider`; Groq already speaks the OpenAI format, so this is nearly a pass-through. Maps httpx timeouts/transport errors/non-200 to `ProviderError`.
- `gemini.py`: `GeminiProvider`; real translation work (`assistant` → `model` role, `systemInstruction`, `generationConfig`, finish reasons `STOP/MAX_TOKENS/SAFETY/RECITATION` → OpenAI values, token usage from `usageMetadata`; synthesises `id` and `created`).
- `mock.py`: `MockProvider(latency_s, failure_rate, failure_status, reply, seed)`; has a `down` switch (hard outage) and a `calls` counter. Used by tests, later the load test and demo outage button.
- `registry.py`: `build_providers(settings)`; always registers `mock`, registers `groq` / `gemini` only if their API key is set. A missing provider is silently skipped by the router.

### `app/routing/`
- `aliases.py`: `Target(provider, model)`, `parse_aliases(spec)` (format `alias=prov:model|prov2:model2,alias2=...`; blank = defaults; malformed = app refuses to start), `resolve(alias, aliases)`.
- `fallback.py`: `FallbackRouter` with `chat()` → `RouteResult(response, target, attempts)` and `stream()` → `StreamResult(chunks, target, attempts)`. Internals: `_route` (shared loop from the flowchart), `_chat_once` / `_first_chunk` / `_next` (apply timeouts), `_backoff` (full jitter: random between 0 and `min(max, base × 2^(n-1))`), `_relay` (stream wrapper doing breaker bookkeeping). `sleep` and `rng` are injectable so tests are deterministic. Also defines `NoProviderAvailable` and `AllCircuitsOpen`.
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
| `REDIS_URL`, `ENVIRONMENT` | see `.env.example` | not used yet (Redis arrives with rate limiting) |

Model names change often. Defaults were verified 2026-10-16 (`fast` = Groq `openai/gpt-oss-20b`, `smart` = `gemini-3.5-flash`); if you see 404s, check the providers' `/models` endpoints.

---

## 10. Tests

Run inside the project's `.venv`: `pytest` and `ruff check .` (93 tests at last update). Provider HTTP calls are faked with `respx`; end-to-end tests use the official `openai` Python client against the in-process app.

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
| `conftest.py` | every app built without an explicit key store gets an in-memory one accepting `test-key` |

---

## 11. Known gaps

- Streamed responses don't capture token usage (needed for cost accounting, 3.3/3.4).
- No SSE keep-alive comments while waiting on a slow first token.
- Circuit-breaker state is per process; several server instances would each have their own.
- No rate limiting yet (3.2) and no metrics yet (5.1).
- Tables come from `create_all` at startup; no Alembic migrations. No endpoints to list or revoke keys (`revoked_at` is honoured but only settable directly in the DB).
- Each request does one DB lookup for the key (no cache); revisit in the profiling pass (5.3).
- No same-provider retry; `Retry-After` on 429 is ignored.

---

## 12. Maintaining this doc

When a feature is completed or the structure changes, update in the same change: the relevant diagram(s), error table (§7), file reference (§8), config (§9), tests (§10), gaps (§11), and the "Last updated" line. Describe what the code does now, not what is planned. Prefer a diagram over a paragraph for any flow, and define any new concept in §3 the first time it appears.
