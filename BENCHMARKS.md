# Benchmarks

<!-- cache-bench -->
## Semantic cache benchmark

Replay set: 541 prompts in 204 groups (156 paraphrase, 60 singleton, 280 near_miss, 45 repeat). Best possible: 337 LLM calls avoided (every prompt after the first of its group). Embedder: `sentence-transformers/all-MiniLM-L6-v2`. Reproduce with `python bench/cache_bench.py`.

| threshold | LLM calls | avoided | hits | false hits | false-hit rate | missed hits |
|---|---|---|---|---|---|---|
| cache off | 541 | 0 (0%) | 0 | 0 | - | 0 |
| 0.70 | 178 | 363 (67%) | 363 | 80 | 22.0% | 7 |
| 0.75 | 183 | 358 (66%) | 358 | 64 | 17.9% | 8 |
| 0.80 | 200 | 341 (63%) | 341 | 53 | 15.5% | 19 |
| 0.85 | 241 | 300 (55%) | 300 | 32 | 10.7% | 51 |
| 0.90 | 334 | 207 (38%) | 207 | 6 | 2.9% | 131 |
| 0.93 | 397 | 144 (27%) | 144 | 2 | 1.4% | 193 |
| 0.95 | 449 | 92 (17%) | 92 | 0 | 0.0% | 245 |
| 0.97 | 492 | 49 (9%) | 49 | 0 | 0.0% | 288 |
| 0.99 | 495 | 46 (9%) | 46 | 0 | 0.0% | 291 |

- **false hit**: a cached answer was served for a prompt from a *different* group (wrong answer, the costly error).
- **missed hit**: the right answer was in the cache but the match fell below the threshold, so an LLM call was made that could have been saved.
- A false hit does not call the LLM or store anything, so calls avoided includes the wrong-answer hits; subtract false hits for *useful* calls avoided.
- The LLM is a counter, and Redis is fakeredis; only the embedder and cache code are real.

## Cache threshold decision

**Keep the default at 0.95** (`CACHE_SIMILARITY_THRESHOLD`). On this set it is the lowest threshold with zero false hits: 92 of 337 possible calls avoided (17%), 0 wrong answers. Dropping to 0.93 saves 52 more calls but serves 2 wrong answers; 0.90 serves 6; 0.85 and below serve 32 or more (>10% of hits wrong).

Why precision wins over hit rate: a missed hit costs one LLM call, while a false hit returns a confidently wrong answer to the caller and nobody notices. The set is deliberately adversarial (280 of 541 prompts are near-misses like "capital of France" vs "capital of Germany", or 25°C vs 30°C), so real traffic with fewer near-misses would see a higher hit rate at the same threshold. The 0.95 hit rate is also low because MiniLM scores many honest paraphrases ("Python: reverse a string, how?") at 0.80-0.93; a larger embedder or a reranking step would be the way to recover them, not a lower threshold.

Caveats: prompts were written by hand/template for this repo, not sampled from real traffic; a single run (the embedder is deterministic, so reruns match).

**Embedder runtime change (2026-12-01).** The same model now runs on ONNX Runtime instead of PyTorch (`sentence-transformers`). Rerunning `bench/cache_bench.py` gave the same table as above, row for row, so the 0.95 decision stands. The load test below ran with the cache off, so it did not use the embedder; it has not been rerun since the deploy changes (for example the database `pool_pre_ping`).

<!-- load-bench -->
## Load test (gateway overhead): baseline

`bench/locustfile.py` driven by `bench/run_load.py`: N simulated users each send one `POST /v1/chat/completions` per second (so N users = N requests/s) to the `mock` provider with a fixed 300 ms delay, for 30 s per step. **Added latency** = Locust's measured response time − 300 ms, i.e. what the gateway (auth, rate limit, routing, logging) adds on top of the upstream.

Setup: cache off, rate limit effectively off (`RATE_LIMIT_RPM=100000000`), real Redis 7 and Postgres 16 containers, **one uvicorn worker** (the Dockerfile's default), Python 3.12 on Linux containers. Everything ran on one laptop (Intel i5-12500H, 12 cores/16 threads, 15.6 GB RAM, Windows 11, Docker Desktop VM with 16 vCPUs) in a Docker network: the load generator, gateway, Redis and Postgres competed for the same CPU. Locust rounds percentiles to ~10 ms above 100 ms. Single run per step.

| target RPS | achieved RPS | requests | failures | p50 added | p95 added | p99 added |
|---|---|---|---|---|---|---|
| 50 | 51 | 1450 | 0 | 50 ms | 100 ms | 150 ms |
| 100 | 101 | 2900 | 0 | 70 ms | 110 ms | 130 ms |
| 200 | 201 | 5800 | 0 | 110 ms | 230 ms | 340 ms |
| 300 | 302 | 8694 | 0 | 230 ms | 430 ms | 550 ms |
| 400 | 399 | 11560 | 0 | 150 ms | 500 ms | 900 ms |
| 500 | 495 | 14351 | 0 | 370 ms | 660 ms | 900 ms |
| 600 | 449 | 13038 | 0 | 900 ms | 1900 ms | 2800 ms |
| 800 | 362 | 10501 | 0 | 1500 ms | 4000 ms | 5500 ms |

**Reading it (baseline, before 5.3).** No request failed at any step. The gateway tracks the target rate up to ~500 RPS; at 600 and 800 it falls behind (achieved < target) and latency climbs steeply (peak achieved 495). **Max sustainable: ~400 RPS** by the rule "achieved ≥ 95% of target and p95 added ≤ 500 ms".

Open question at the time of this first run: added latency was 50-110 ms at 50-200 RPS, far above the ~14 ms of a single idle request, while the gateway used only ~36% of a core. The "Profiling pass" section below explains and fixes it.

Method notes (things that distorted earlier runs and are now handled): use `127.0.0.1`, not `localhost`, as the target on Windows (each new connection otherwise waits ~2 s on IPv6 fallback, which wrecked p99); Locust users get a random start offset, otherwise all users fire in the same instant each second and create artificial bursts; a first attempt with the gateway running natively on Windows gave similar numbers, with a ~10 ms floor from the Windows timer granularity on `asyncio.sleep`.

Reproduce: start Redis and Postgres, run the gateway with `MOCK_LATENCY_S=0.3 CACHE_ENABLED=false RATE_LIMIT_RPM=100000000 ADMIN_TOKEN=...`, create a key with `POST /admin/keys`, then `GATEWAY_API_KEY=gw-... python bench/run_load.py --steps 50,100,200,300,400,500,600,800`.

## Profiling pass (5.3): API-key lookup

**Finding.** A scratch wrapper (not committed) timed each stage of the request path at 200 RPS, in the same container setup:

| stage | mean | p99 |
|---|---|---|
| API-key lookup (Postgres, every request) | **85 ms** | 228 ms |
| rate-limit check (Redis Lua) | 2.7 ms | 7 ms |
| provider call (mock, 300 ms sleep) | 300.5 ms | 303 ms |
| token recording (Redis) | 1.4 ms | 7 ms |

The key lookup, a Postgres query per request, was by far the biggest cost and explained the unexplained 50-110 ms. It was a known gap from 3.1. A single idle request hides it because the database only gets slow once many requests wait on it at once; the gateway's CPU was low because requests were waiting, not computing.

**Fix.** `CachingKeyStore` (in `app/auth/store.py`) keeps found keys in memory for `KEY_CACHE_TTL_S` (default 30 s; 0 disables), shares one database call between concurrent lookups of the same key, never caches unknown keys, and is size-bounded. Trade-off: a revoked key keeps working for up to the TTL (there is no revoke endpoint yet). Also added finer latency histogram buckets (0.3, 0.35, 0.4 s) so the 300 ms + overhead range is visible in `/metrics`.

**Before / after** (same machine, same setup, one run per step; *added* latency; "before" is the baseline table above):

| target RPS | achieved before → after | p50 before → after | p95 before → after | p99 before → after |
|---|---|---|---|---|
| 50 | 51 → 51 | 50 → 20 ms | 100 → 50 ms | 150 → 70 ms |
| 100 | 101 → 101 | 70 → 30 ms | 110 → 70 ms | 130 → 80 ms |
| 200 | 201 → 202 | 110 → 50 ms | 230 → 110 ms | 340 → 120 ms |
| 300 | 302 → 303 | 230 → 50 ms | 430 → 130 ms | 550 → 160 ms |
| 400 | 399 → 403 | 150 → 60 ms | 500 → 180 ms | 900 → 220 ms |
| 500 | 495 → 501 | 370 → 60 ms | 660 → 220 ms | 900 → 250 ms |
| 600 | 449 → 599 | 900 → 140 ms | 1900 → 300 ms | 2800 → 360 ms |
| 800 | 362 → 767 | 1500 → 250 ms | 4000 → 800 ms | 5500 → 1200 ms |
| 1000 | - → 688 | - → 700 ms | - → 1700 ms | - → 2200 ms |
| 1200 | - → 662 | - → 900 ms | - → 1700 ms | - → 2300 ms |

No failures at any step. **Max sustainable RPS (same rule: achieved ≥ 95% of target and p95 added ≤ 500 ms): ~400 → ~600** (at 600: p95 added 300 ms; at 800 it reaches 767 RPS but p95 is 800 ms). Peak achieved RPS: 495 → 767. At 200 RPS, p95 added latency fell from 230 ms to 110 ms.

**Still unexplained.** Added latency at 50 RPS is still ~20 ms (one idle request adds only a few ms), so something else still queues a little. A second profile at 200 RPS (with the profiling wrapper, which itself perturbs timing) showed the lookup at 0.01 ms, with the two Redis calls (rate-limit check, token recording) as the largest remaining stages but with noisy tails; that is where to look next. Redis is touched twice per request and could be one round trip.

Caveats: same single-laptop, shared-CPU setup as the baseline; a single run per step, so differences of a few ms at low RPS are within noise; the 1000-1200 steps were not run for the baseline.
