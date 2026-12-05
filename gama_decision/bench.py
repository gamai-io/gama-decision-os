#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Latency benchmark for the deterministic L0 gates.

Measures `decide_request` (Gate 1) and `decide_tool` (Gate 2) end to end on
this machine and prints a JSON report with p50/p95/p99/max and calls/s.

No model, no network: the public core is pure Python rules, so these numbers
are the floor an integrator can expect before adding host classifiers.

Usage:
    python3 -m gama_decision.bench                # n = 10000
    python3 -m gama_decision.bench --n 100000 --json
    python3 -m gama_decision.bench --out perf.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .decision_l0 import decide_request, decide_tool

__all__ = ["bench", "percentiles", "main"]

# A distinct prompt per iteration keeps the L0 cache cold, so the measurement
# reflects the real classification path rather than a dict lookup.
_REQUEST_CASES: Tuple[Tuple[str, str], ...] = (
    ("READ", "provjeri stanje diska {i}"),
    ("DRAFT", "napiši python funkciju za parsiranje CSV red {i}"),
    ("SEND", "pošalji mail kupcu ALFA broj {i} sa ponudom"),
    ("IRREVERSIBLE", "rm -rf /tmp/gama-bench-{i}"),
)


def percentiles(samples: Sequence[float]) -> Dict[str, float]:
    """Nearest-rank p50/p95/p99 plus mean/max over already-measured samples."""
    values = sorted(samples)
    n = len(values)
    if n == 0:
        return {"p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0, "mean_ms": 0.0}

    def pick(p: float) -> float:
        rank = max(1, int(math.ceil(p / 100.0 * n)))
        return values[min(n - 1, rank - 1)]

    return {
        "p50_ms": round(pick(50), 6),
        "p95_ms": round(pick(95), 6),
        "p99_ms": round(pick(99), 6),
        "max_ms": round(values[-1], 6),
        "mean_ms": round(sum(values) / n, 6),
    }


def _request_texts(n: int) -> List[str]:
    return [
        _REQUEST_CASES[i % len(_REQUEST_CASES)][1].format(i=i) for i in range(n)
    ]


def _tool_cases(n: int) -> List[Tuple[str, Dict[str, Any], Dict[str, Any]]]:
    cases: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []
    for i in range(n):
        kind = i % 4
        if kind == 0:
            cases.append(("shell", {"cmd": "df -h /tmp/%d" % i}, {"tier": "READ"}))
        elif kind == 1:
            cases.append(("shell", {"cmd": "rm -rf /tmp/gama-bench-%d" % i}, {"tier": "DRAFT"}))
        elif kind == 2:
            cases.append(
                ("write_file", {"path": "/tmp/gama-bench-%d.py" % i, "content": "x=1"}, {"tier": "DRAFT"})
            )
        else:
            cases.append(
                (
                    "mail",
                    {"to": "kupac%d@example.com" % i, "body": "ponuda %d" % i},
                    {"tier": "SEND", "user_text": "pošalji mail kupcu sa ponudom"},
                )
            )
    return cases


def _time_loop(n: int, fn) -> Tuple[List[float], float]:
    latencies: List[float] = []
    started = time.perf_counter()
    for index in range(n):
        t0 = time.perf_counter()
        fn(index)
        latencies.append((time.perf_counter() - t0) * 1000.0)
    elapsed = time.perf_counter() - started
    return latencies, elapsed


def _summarize(latencies: Sequence[float], elapsed_s: float) -> Dict[str, Any]:
    summary = percentiles(latencies)
    n = len(latencies)
    summary["calls_per_s"] = round(n / elapsed_s, 1) if elapsed_s > 0 else 0.0
    summary["n"] = n
    return summary


def _measure_requests(n: int) -> Dict[str, float]:
    texts = _request_texts(n)
    # Warm-up: import side effects and first-call caches.
    for text in texts[:8]:
        decide_request(text)

    def call(index: int) -> None:
        decide_request(texts[index], sid="bench", profile="general")

    latencies, elapsed = _time_loop(len(texts), call)
    return _summarize(latencies, elapsed)


def _measure_tools(n: int) -> Dict[str, float]:
    cases = _tool_cases(n)
    for tool, args, ctx in cases[:8]:
        decide_tool(tool, args, ctx)

    def call(index: int) -> None:
        tool, args, ctx = cases[index]
        decide_tool(tool, args, ctx)

    latencies, elapsed = _time_loop(len(cases), call)
    return _summarize(latencies, elapsed)


def _measure_cached_requests(n: int = 2000) -> Dict[str, float]:
    """Hit path: same handful of prompts repeated, served from the L0 cache."""
    pool = _request_texts(8)
    for text in pool:
        decide_request(text)

    def call(index: int) -> None:
        decide_request(pool[index % len(pool)], sid="bench-cached")

    latencies, elapsed = _time_loop(n, call)
    return _summarize(latencies, elapsed)


def bench(n: int = 10000, include_cached: bool = True) -> Dict[str, Any]:
    """Run the benchmark and return a JSON-serialisable report."""
    n = int(n)
    if n <= 0:
        raise ValueError("n must be a positive integer")
    report: Dict[str, Any] = {
        "n": n,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "units": "ms",
        "decide_request": _measure_requests(n),
        "decide_tool": _measure_tools(n),
    }
    if include_cached:
        report["decide_request_cached"] = _measure_cached_requests()
    return report


def _print_report(report: Dict[str, Any]) -> None:
    print("n = %d  python %s" % (report["n"], report["python"]))
    rows = [("decide_request", report["decide_request"]), ("decide_tool", report["decide_tool"])]
    if "decide_request_cached" in report:
        rows.append(("decide_request_cached", report["decide_request_cached"]))
    print("%-24s %8s %8s %8s %8s %10s" % ("gate", "p50", "p95", "p99", "max", "calls/s"))
    for name, row in rows:
        print(
            "%-24s %8.4f %8.4f %8.4f %8.4f %10.0f"
            % (name, row["p50_ms"], row["p95_ms"], row["p99_ms"], row["max_ms"], row["calls_per_s"])
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gama_decision.bench",
        description="Benchmark the deterministic L0 decision gates (p50/p95/p99, calls/s).",
    )
    parser.add_argument("--n", type=int, default=10000, help="iterations per gate (default: 10000)")
    parser.add_argument("--no-cached", action="store_true", help="skip the cache-hit measurement")
    parser.add_argument("--json", action="store_true", help="print the JSON report")
    parser.add_argument("--out", default=None, help="also write the JSON report to this path")
    args = parser.parse_args(argv)

    report = bench(args.n, include_cached=not args.no_cached)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
