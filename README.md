# LLM Gateway

An OpenAI-compatible gateway that sits between your apps and LLM providers (Groq, Google Gemini). Point any OpenAI client at it by changing only the `base_url`.

> **Not hosted yet.** There is no public demo URL for now; [run it locally](#run-it-locally).

![Demo: a live answer, a cache hit, a simulated outage with failover, then the dashboard](docs/images/demo.gif)

## See it in action

All screenshots come from a local run with real Groq and Gemini API calls. The backup model was set to `gemini-flash-lite-latest` for this recording (the default is `gemini-3.5-flash`). It has no entry in the price table, so its cost shows as "—" and the dashboard counts it as $0.

### 1. Playground

Type a prompt or pick an example. The checklist at the top guides you through the three main features.

<img src="docs/images/playground.png" alt="Playground with an empty prompt box, example prompts and the outage switch" width="700">

### 2. A live answer

Each answer shows which provider and model replied, whether the cache was used, the latency, the tokens and the notional cost.

<img src="docs/images/live-answer.png" alt="An answer from Groq marked as a cache miss, with latency, tokens and cost" width="700">

### 3. Semantic cache hit

Send the same question again and the cache answers it without calling a provider: in this run, in 27 ms instead of 838 ms, with no tokens used.

<img src="docs/images/cache-hit.png" alt="The same answer marked as a cache hit with zero tokens and zero cost" width="700">

### 4. Failover during an outage

Switch on the simulated outage and ask something new. Groq is treated as down for your session only, so Gemini answers and the response is marked "failed over from groq".

<img src="docs/images/failover.png" alt="Outage switch on; the answer comes from Gemini with a 'failed over from groq' badge" width="700">

### 5. Dashboard

The Dashboard tab shows requests over time, cache hit rate, failovers and notional spend by provider, for the last 24 hours or 7 days. It counts playground traffic only.

<img src="docs/images/dashboard.png" alt="Dashboard with summary tiles and four charts" width="700">

## Features

- **OpenAI-compatible API**: `POST /v1/chat/completions`, including streaming (SSE).
- **Model aliases**: clients ask for `fast` or `smart`; the gateway maps each alias to an ordered chain of `provider:model` targets.
- **Fallback**: if a provider times out, returns 429 or 5xx, the next target in the chain is tried (with jittered exponential backoff).
- **Circuit breaker**: providers that keep failing are skipped for a while.
- **API keys**: created through an admin endpoint; only the SHA-256 hash is stored.
- **Per-key rate limits**: requests/minute (sliding window) and tokens/day, enforced atomically in Redis.
- **Request log and usage**: every request is logged in the background to Postgres; `GET /v1/usage` reports notional cost per day and provider.

- **Semantic cache**: repeated or paraphrased temperature-0 prompts are answered from Redis.
- **Public demo API**: `POST /demo/chat` needs no key (per-IP and global daily limits, saved example answers when exhausted); `POST /demo/outage` simulates a provider outage for one visitor's session.

- **Playground and dashboard** (`frontend/`): a React site to try the gateway, see cache hits, simulate a provider outage, and chart the demo traffic.

Planned: deployment, CI (see [PLAN.md](PLAN.md)).

## Run it locally

Requires Docker with Compose, and Node 20+ for the web UI.

**1. Start the backend** (gateway, Postgres and Redis):

```bash
cp .env.example .env        # then fill in GROQ_API_KEY and/or GEMINI_API_KEY, and set ADMIN_TOKEN
docker compose up --build
```

The gateway runs on `http://localhost:8000`. Failover needs both provider keys.

**2. Start the web UI** in a second terminal:

```bash
cd frontend
npm install
npm run dev
```

**3. Open <http://localhost:5173>** and follow the checklist. The dashboard is at <http://localhost:5173/#/dashboard>.

### If something goes wrong

- **Port 5432 or 6379 is already in use:** a locally installed Postgres or Redis is probably running. Stop it, or remove the `ports:` entry of that service in `docker-compose.yml` (the gateway reaches it over Docker's internal network).
- **"The model providers couldn't answer right now":** run `docker compose logs app` to see the provider's error. Free tiers have daily quotas, and a 429 can mean one is used up. Model names also change; you can override them with `MODEL_ALIASES`.
- **No live requests left:** the playground allows 10 per IP per day. Raise `DEMO_IP_DAILY_LIMIT` in `.env`.

### Create an API key

```bash
curl -X POST http://localhost:8000/admin/keys \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "my-app"}'
```

The plaintext key (`gw-...`) is returned **once**; save it.

### Make a request

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw-YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "fast", "messages": [{"role": "user", "content": "Hello!"}]}'
```

Or with the official OpenAI Python client:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="gw-YOUR_KEY")
reply = client.chat.completions.create(
    model="fast",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(reply.choices[0].message.content)
```

The response includes an `x-gateway-provider` header telling you which provider answered.

## Endpoints

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /v1/chat/completions` | API key | Chat completion (JSON or `stream: true`) |
| `GET /v1/usage?from=&to=` | API key | Your own usage and notional cost, by day and provider |
| `POST /admin/keys` | `ADMIN_TOKEN` | Create an API key |
| `POST /demo/chat` | none (IP-limited) | Playground chat; returns provider, cache hit/miss, latency, tokens, cost |
| `POST /demo/outage` | none | Switch a simulated primary-provider outage on/off for a session id |
| `GET /demo/examples` | none | Example prompts that have saved answers |
| `GET /health` | none | Liveness check |

Errors use OpenAI's `{"error": {...}}` envelope; see the error table in [ARCHITECTURE.md](ARCHITECTURE.md#7-error-reference).

## Configuration

Set through environment variables or `.env` (see [.env.example](.env.example)).

| Variable | Default | Description |
|---|---|---|
| `GROQ_API_KEY`, `GEMINI_API_KEY` | empty | A provider is enabled only when its key is set |
| `ADMIN_TOKEN` | blank | Secret for `/admin/keys`; blank disables the admin API |
| `MODEL_ALIASES` | built-in `fast`, `smart` | Format: `alias=prov:model\|prov2:model,alias2=...` |
| `DATABASE_URL` | local Postgres | Key store and request log |
| `REDIS_URL` | local Redis | Rate limiter |
| `RATE_LIMIT_RPM` | 60 | Requests per minute per key |
| `RATE_LIMIT_TOKENS_PER_DAY` | 0 | Tokens per UTC day per key (0 = unlimited) |
| `PROVIDER_TIMEOUT_S` | 30 | Per-attempt provider timeout |
| `CORS_ORIGINS` | blank | Browser origins allowed to call the API, comma-separated |
| `ENVIRONMENT`, `METRICS_TOKEN` | `dev`, blank | `/metrics` needs the token if set; with none it is open only in `dev` (the Docker image defaults to `production`) |
| `DEMO_IP_DAILY_LIMIT`, `DEMO_GLOBAL_DAILY_CAP` | 10, 200 | Live `/demo/chat` requests per IP / in total per UTC day |
| `DEMO_TRUSTED_PROXY_HOPS` | 0 | Proxies in front of the app, so the visitor's IP is read from `X-Forwarded-For` |

Backoff and circuit-breaker settings are listed in [ARCHITECTURE.md](ARCHITECTURE.md#9-configuration).

## Frontend development

In dev, the Vite server forwards `/demo` and `/health` to the backend on port 8000. Set `GATEWAY_URL` to use a backend elsewhere. For a deployed build set `VITE_API_BASE` (see `frontend/.env.example`).

```bash
cd frontend
npm test           # vitest
npm run build      # type-check + production build into frontend/dist
```

## Deployment

Not deployed yet. The plan is: backend on Render (`render.yaml`), Postgres on Neon, Redis on Upstash, frontend on Vercel. The steps are listed under feature 6.4 in [PLAN.md](PLAN.md); the settings are explained in [ARCHITECTURE.md](ARCHITECTURE.md#deployment).

## Local development

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

docker compose up -d redis postgres   # services the app talks to
uvicorn app.main:app --reload
```

Run the checks:

```bash
pytest
ruff check .
```

Tests need no running services: provider HTTP calls are faked with `respx`, and the database and Redis are replaced by in-memory/sqlite/`fakeredis` versions.

## Project docs

- [ARCHITECTURE.md](ARCHITECTURE.md): how the code works now, with diagrams and a file reference.
- [PLAN.md](PLAN.md): the roadmap.
- [DEVLOG.md](DEVLOG.md): what happened when.
