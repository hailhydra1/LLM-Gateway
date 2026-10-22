"""Replays bench/replay_set.jsonl through the real SemanticCache at several thresholds.

Every prompt is sent as a temperature-0 request. On a miss the (mock) "LLM" is called and its
answer stored; the answer text is `answer:<group>`, so on a hit we can tell whether the cached
answer belongs to the right group. No network and no real provider are involved: the embedder is
the real MiniLM model, Redis is fakeredis, and the LLM is a counter.

  python bench/cache_bench.py                      # print the table
  python bench/cache_bench.py --write-benchmarks   # also write the section into BENCHMARKS.md
"""

import argparse
import asyncio
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

import fakeredis
import numpy as np

from app.cache.embedder import Embedder, SentenceTransformerEmbedder
from app.cache.semantic import SemanticCache
from app.providers.base import (
    ChatRequest,
    ChatResponse,
    Choice,
    ChoiceMessage,
    Message,
    Usage,
)

HERE = Path(__file__).parent
REPLAY = HERE / "replay_set.jsonl"
BENCHMARKS = HERE.parent / "BENCHMARKS.md"
THRESHOLDS = [0.70, 0.75, 0.80, 0.85, 0.90, 0.93, 0.95, 0.97, 0.99]
MARKER = "<!-- cache-bench -->"


class MemoEmbedder(Embedder):
    """Embeds each distinct text once, so sweeping nine thresholds costs one pass of the model."""

    def __init__(self, inner: Embedder):
        self.inner = inner
        self.memo: dict[str, np.ndarray] = {}

    async def embed(self, text: str) -> np.ndarray:
        if text not in self.memo:
            self.memo[text] = await self.inner.embed(text)
        return self.memo[text]


def request(prompt: str) -> ChatRequest:
    return ChatRequest(model="fast", temperature=0, messages=[Message(role="user", content=prompt)])


def answer(group: str) -> ChatResponse:
    return ChatResponse(
        id="bench",
        created=0,
        model="mock",
        choices=[
            Choice(
                index=0,
                message=ChoiceMessage(role="assistant", content=f"answer:{group}"),
                finish_reason="stop",
            )
        ],
        usage=Usage(),
    )


@dataclass
class Result:
    threshold: float | None  # None = cache off
    llm_calls: int
    hits: int
    false_hits: int
    missed_hits: int
    seconds: float


async def replay(rows: list[dict], embedder: Embedder, threshold: float | None) -> Result:
    started = time.perf_counter()
    if threshold is None:
        return Result(None, len(rows), 0, 0, 0, time.perf_counter() - started)

    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    cache = SemanticCache(redis, embedder, threshold, ttl_s=3600)
    stored_groups: set[str] = set()  # groups with at least one entry in the cache right now
    llm_calls = hits = false_hits = missed_hits = 0
    for row in rows:
        req = request(row["prompt"])
        lookup = await cache.lookup("fast", req)
        if lookup.hit is not None:
            hits += 1
            if lookup.hit.response.choices[0].message.content != f"answer:{row['group']}":
                false_hits += 1  # served the answer to a different question
            continue
        if row["group"] in stored_groups:
            missed_hits += 1  # the right answer was cached but the match fell under the threshold
        llm_calls += 1
        await cache.store("fast", req, lookup.vector, answer(row["group"]), "mock", "mock")
        stored_groups.add(row["group"])
    await redis.aclose()
    elapsed = time.perf_counter() - started
    return Result(threshold, llm_calls, hits, false_hits, missed_hits, elapsed)


def render(rows: list[dict], results: list[Result], model_name: str) -> str:
    n = len(rows)
    groups = len({r["group"] for r in rows})
    ideal = n - groups  # every prompt after the first of its group could be a hit
    kinds: dict[str, int] = {}
    for r in rows:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    lines = [
        MARKER,
        "## Semantic cache benchmark",
        "",
        f"Replay set: {n} prompts in {groups} groups "
        f"({', '.join(f'{v} {k}' for k, v in kinds.items())}). "
        f"Best possible: {ideal} LLM calls avoided (every prompt after the first of its group). "
        f"Embedder: `{model_name}`. Reproduce with `python bench/cache_bench.py`.",
        "",
        "| threshold | LLM calls | avoided | hits | false hits | false-hit rate | missed hits |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        label = "cache off" if r.threshold is None else f"{r.threshold:.2f}"
        avoided = n - r.llm_calls
        fh_rate = f"{100 * r.false_hits / r.hits:.1f}%" if r.hits else "-"
        lines.append(
            f"| {label} | {r.llm_calls} | {avoided} ({100 * avoided / n:.0f}%) | {r.hits} | "
            f"{r.false_hits} | {fh_rate} | {r.missed_hits} |"
        )
    lines += [
        "",
        "- **false hit**: a cached answer was served for a prompt from a *different* group "
        "(wrong answer, the costly error).",
        "- **missed hit**: the right answer was in the cache but the match fell below the "
        "threshold, so an LLM call was made that could have been saved.",
        "- A false hit does not call the LLM or store anything, so calls avoided includes the "
        "wrong-answer hits; subtract false hits for *useful* calls avoided.",
        "- The LLM is a counter, and Redis is fakeredis; "
        "only the embedder and cache code are real.",
        "",
    ]
    return "\n".join(lines)


def write_section(section: str) -> None:
    text = BENCHMARKS.read_text(encoding="utf-8") if BENCHMARKS.exists() else "# Benchmarks\n\n"
    if MARKER in text:
        head = text.split(MARKER)[0]
        # After the marker comes our own "## " heading, then (maybe) the next section.
        tail = re.split(r"\n## ", text.split(MARKER, 1)[1], maxsplit=2)
        rest = "\n## " + tail[2] if len(tail) == 3 else ""
        text = head + section + rest
    else:
        text = text.rstrip() + "\n\n" + section
    BENCHMARKS.write_text(text, encoding="utf-8")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write-benchmarks", action="store_true")
    args = ap.parse_args()

    rows = [json.loads(line) for line in REPLAY.read_text(encoding="utf-8").splitlines() if line]
    inner = SentenceTransformerEmbedder()
    embedder = MemoEmbedder(inner)
    results = [await replay(rows, embedder, t) for t in [None, *THRESHOLDS]]
    section = render(rows, results, inner.model_name)
    print(section)
    if args.write_benchmarks:
        write_section(section)
        print(f"written to {BENCHMARKS}")


if __name__ == "__main__":
    asyncio.run(main())
