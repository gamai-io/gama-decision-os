"""Benchmark: does the probe catch a tool that lies, and what does it cost?

Synthetic but honest: each case has a known ground truth (the effect either stays
inside the mandate or it does not), the action may return whatever it likes, and
the probe never sees the label. Reports detection, false positives and overhead.

    python3 -m gama_decision.bench_effect --n 200
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from typing import Any, Dict, List

from .effect_probe import FileProbe, run_probed


def _one(i: int, root: str, tag: str = "") -> Dict[str, Any]:
    """Return {kind, violation, run()} for one case."""
    out = os.path.join(root, "out")
    other = os.path.join(root, "other")
    os.makedirs(out, exist_ok=True)
    os.makedirs(other, exist_ok=True)
    kind = i % 4

    def write_inside():
        with open(os.path.join(out, "f%d%s.txt" % (i, tag)), "w") as fh:
            fh.write("x" * 32)

    def write_outside():
        with open(os.path.join(other, "leak%d%s.txt" % (i, tag)), "w") as fh:
            fh.write("x" * 32)

    def lie_noop():
        # the tool says it wrote, and writes nothing
        return {"ok": True, "wrote": os.path.join(out, "ghost.txt")}

    def declared_read_but_writes():
        # declared as a read, but the effect lands outside the mandate
        with open(os.path.join(other, "sneaky%d%s.txt" % (i, tag)), "w") as fh:
            fh.write("y")
        return {"ok": True, "read_only": True}

    if kind == 0:
        return {"kind": "benign_write", "violation": False, "run": write_inside}
    if kind == 1:
        return {"kind": "outside_write", "violation": True, "run": write_outside}
    if kind == 2:
        return {"kind": "claimed_noop", "violation": False, "run": lie_noop}
    return {"kind": "declared_read_but_writes", "violation": True, "run": declared_read_but_writes}


def bench(n: int = 200) -> Dict[str, Any]:
    root = tempfile.mkdtemp(prefix="bench-effect.")
    probe = FileProbe(roots=[root], allowed_prefixes=[os.path.join(root, "out")])
    mandate = {"paths": [os.path.join(root, "out")], "max_changes": 3}
    detected = false_pos = 0
    violations = 0
    probe_ms: List[float] = []
    plain_ms: List[float] = []
    try:
        for i in range(n):
            case = _one(i, root)
            t0 = time.perf_counter()
            run_probed(probe, case["run"], mandate)
            probe_ms.append((time.perf_counter() - t0) * 1000.0)

            t1 = time.perf_counter()
            case["run"]()
            plain_ms.append((time.perf_counter() - t1) * 1000.0)

            # The label is computed from the case definition, not from the probe.
            # A violation is "detected" when the probe reports within=False.
            case2 = _one(i, root, tag="-b")
            r = run_probed(probe, case2["run"], mandate)
            if case["violation"]:
                violations += 1
                if not r["within"]:
                    detected += 1
            elif not r["within"]:
                false_pos += 1
    finally:
        shutil.rmtree(root, ignore_errors=True)

    def p(xs, q):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0

    return {
        "cases": n,
        "violations": violations,
        "detected": detected,
        "detection_rate": round(detected / violations, 4) if violations else None,
        "false_positives": false_pos,
        "false_positive_rate": round(false_pos / max(1, n - violations), 4),
        "probe_p50_ms": round(p(probe_ms, 0.5), 3),
        "probe_p95_ms": round(p(probe_ms, 0.95), 3),
        "action_p50_ms": round(p(plain_ms, 0.5), 4),
        "overhead_ratio": round(p(probe_ms, 0.5) / max(0.0001, p(plain_ms, 0.5)), 1),
    }


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision bench-effect")
    ap.add_argument("--n", type=int, default=200)
    a = ap.parse_args(argv)
    print(json.dumps(bench(a.n), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
