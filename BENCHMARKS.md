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
