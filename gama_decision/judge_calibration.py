"""Calibration of a judge before you trust its threshold.

A threshold like "allow when p >= 0.80" is only meaningful if p=0.80 really means
80%. This module measures that on your own data: expected calibration error
(ECE), Brier score and a reliability table, plus a verdict on whether the
threshold you plan to use is defensible.

Input is a list of pairs: the judge's probability and what actually happened.

    python3 -m gama_decision.judge_calibration data.jsonl
    {"ece":0.041,"brier":0.122,"n":500,"trustworthy":true,...}

Line format: {"p": 0.83, "y": 1}  (y is 1/0 or true/false)
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


def _pair(item: Any) -> Tuple[float, int]:
    if isinstance(item, dict):
        p = item.get("p", item.get("probability"))
        y = item.get("y", item.get("outcome", item.get("label")))
    else:
        p, y = item[0], item[1]
    p = float(p)
    if isinstance(y, str):
        y = 1 if y.strip().lower() in ("1", "true", "yes", "y") else 0
    y = 1 if bool(y) else 0
    if not 0.0 <= p <= 1.0:
        raise ValueError("probability outside [0, 1]: %r" % p)
    return p, y


def reliability(pairs: Sequence[Tuple[float, int]], bins: int = 10) -> List[Dict[str, Any]]:
    rows = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        bucket = [(p, y) for p, y in pairs if (lo <= p < hi) or (b == bins - 1 and p == 1.0)]
        if not bucket:
            continue
        rows.append({
            "bin": "[%.1f,%.1f)" % (lo, hi),
            "n": len(bucket),
            "mean_p": round(sum(p for p, _ in bucket) / len(bucket), 4),
            "observed": round(sum(y for _, y in bucket) / len(bucket), 4),
        })
    return rows


def calibrate(pairs: Iterable[Any], bins: int = 10, ece_limit: float = 0.05) -> Dict[str, Any]:
    data = [_pair(x) for x in pairs]
    n = len(data)
    if n == 0:
        return {"n": 0, "err": "no_data"}
    brier = sum((p - y) ** 2 for p, y in data) / n
    rows = reliability(data, bins)
    ece = sum(row["n"] * abs(row["mean_p"] - row["observed"]) for row in rows) / n
    # A judge is usable at a threshold when it is calibrated overall and does not
    # collapse every prediction into one bin (n distinct probabilities).
    distinct = len({round(p, 3) for p, _ in data})
    trustworthy = ece <= ece_limit and distinct >= 3 and n >= 50
    return {
        "n": n,
        "ece": round(ece, 4),
        "brier": round(brier, 4),
        "ece_limit": ece_limit,
        "distinct_probabilities": distinct,
        "trustworthy": trustworthy,
        "verdict": ("thresholds are defensible on this data" if trustworthy
                    else "do not trust a threshold yet: %s" %
                    ("too few samples" if n < 50 else
                     "probabilities collapse" if distinct < 3 else
                     "miscalibrated (ECE %.3f > %.3f)" % (ece, ece_limit))),
        "reliability": rows,
    }


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision judge-calibration")
    ap.add_argument("path", help="JSONL with {p, y} per line, or a JSON array")
    ap.add_argument("--bins", type=int, default=10)
    ap.add_argument("--ece-limit", type=float, default=0.05)
    a = ap.parse_args(argv)
    text = open(a.path, encoding="utf-8").read().strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    out = calibrate(rows, bins=a.bins, ece_limit=a.ece_limit)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("trustworthy") else 1


if __name__ == "__main__":
    sys.exit(main())
