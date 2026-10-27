"""Step up the request rate against a running gateway and print a Markdown results table.

Prereqs: gateway running with MOCK_LATENCY_S=0.3, CACHE_ENABLED=false and a high
RATE_LIMIT_RPM; an API key in GATEWAY_API_KEY. Each step runs `bench/locustfile.py` headless
with N users (= N requests/second) and reads Locust's CSV summary.

  python bench/run_load.py --steps 50,100,200,400 --duration 30
"""

import argparse
import csv
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run_step(host: str, rps: int, duration: int, out: Path) -> dict[str, str]:
    prefix = out / f"step_{rps}"
    subprocess.run(
        [
            sys.executable, "-m", "locust", "-f", str(HERE / "locustfile.py"),
            "--host", host, "--headless", "-u", str(rps), "-r", str(rps),
            "-t", f"{duration}s", "--reset-stats", "--csv", str(prefix), "--only-summary",
        ],
        capture_output=True,  # exit 1 only means some requests failed; the CSV is still written
    )  # fmt: skip
    with open(f"{prefix}_stats.csv", newline="", encoding="utf-8") as f:
        return next(r for r in csv.DictReader(f) if r["Name"] == "Aggregated")


def added(row: dict[str, str], col: str, upstream_ms: float) -> str:
    return f"{float(row[col]) - upstream_ms:.0f} ms"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="http://127.0.0.1:8000")
    p.add_argument("--steps", default="50,100,200,400", help="comma-separated target RPS values")
    p.add_argument("--duration", type=int, default=30, help="seconds per step")
    p.add_argument("--upstream-ms", type=float, default=300, help="mock provider delay")
    args = p.parse_args()
    if "GATEWAY_API_KEY" not in os.environ:
        sys.exit("set GATEWAY_API_KEY")

    print("| target RPS | achieved RPS | requests | failures | p50 added | p95 added | p99 added |")
    print("|---|---|---|---|---|---|---|")
    with tempfile.TemporaryDirectory() as tmp:
        for rps in (int(s) for s in args.steps.split(",")):
            row = run_step(args.host, rps, args.duration, Path(tmp))

            p50, p95, p99 = (added(row, c, args.upstream_ms) for c in ("50%", "95%", "99%"))
            print(
                f"| {rps} | {float(row['Requests/s']):.0f} | {row['Request Count']} "
                f"| {row['Failure Count']} | {p50} | {p95} | {p99} |",
                flush=True,
            )


if __name__ == "__main__":
    main()
