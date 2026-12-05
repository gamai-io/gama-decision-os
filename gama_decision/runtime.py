"""The sandbox decision, tied to a measured runtime instead of a word.

`decision: sandbox` is only useful if the caller knows *where* the action will run
and *what that costs*. This module carries the runtimes we measured (runc, gVisor,
Firecracker, bare process) with the numbers and the source, and turns a task
profile into one runtime plus a receipt.

Measured on the VM lab host (10 vCPU, GTX 1660S), 2026-10-31, ns/op for four
micro-operations plus cold-start and snapshot-restore where they apply:

    runtime       op1     op2      op3     op4      boot      restore
    bare          92      1306     500     60.9us   -         -
    runc          110     1556     953     56.1us   -         -
    gVisor        751     5513     3182    820us    -         -
    firecracker   54      1416     358     82us     1.846s    2.286ms

Source: /opt/gama-vmlab-lab measurements, summarised in the repository README of
`gamai-io/gama-cell`. Re-measure with `python3 -m gama_decision.runtime --check`
where the runtimes are installed; the table here is a reference, not a promise.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from typing import Any, Dict, List, Optional

RUNTIMES: Dict[str, Dict[str, Any]] = {
    "bare": {"isolation": "none", "boot_ms": 0.0, "restore_ms": None,
             "ops_ns": [92, 1306, 500, 60900], "gpu": True, "net": True},
    "runc": {"isolation": "namespace", "boot_ms": 0.0, "restore_ms": None,
             "ops_ns": [110, 1556, 953, 56100], "gpu": True, "net": True},
    "gvisor": {"isolation": "user-space kernel", "boot_ms": 0.0, "restore_ms": None,
               "ops_ns": [751, 5513, 3182, 820000], "gpu": False, "net": True},
    "firecracker": {"isolation": "microVM", "boot_ms": 1846.0, "restore_ms": 2.286,
                    "ops_ns": [54, 1416, 358, 82000], "gpu": False, "net": True},
}

ISOLATION_RANK = {"none": 0, "namespace": 1, "user-space kernel": 2, "microVM": 3}


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def choose_runtime(task: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Pick the cheapest runtime that still meets the isolation the task needs.

    ``task`` keys (all optional): ``irreversible`` (bool), ``untrusted`` (bool),
    ``needs_gpu`` (bool), ``latency_budget_ms`` (float).
    """
    t = task or {}
    needs = 0
    if t.get("untrusted"):
        needs = 2
    if t.get("irreversible"):
        needs = max(needs, 3)

    candidates: List[str] = []
    for name, r in RUNTIMES.items():
        if ISOLATION_RANK[r["isolation"]] < needs:
            continue
        if t.get("needs_gpu") and not r["gpu"]:
            continue
        candidates.append(name)

    if not candidates:
        return {"runtime": None, "reason": "no runtime meets the isolation and GPU requirements"}

    def cost(name: str) -> float:
        r = RUNTIMES[name]
        boot = r["restore_ms"] if r["restore_ms"] is not None else r["boot_ms"]
        return float(boot) + sum(r["ops_ns"]) / 1e6

    candidates.sort(key=cost)
    best = candidates[0]
    budget = t.get("latency_budget_ms")
    if budget is not None and cost(best) > float(budget):
        return {"runtime": None, "reason": "cheapest sufficient runtime exceeds the latency budget",
                "cost_ms": round(cost(best), 3), "budget_ms": budget}
    return {"runtime": best, "isolation": RUNTIMES[best]["isolation"],
            "cost_ms": round(cost(best), 3), "alternatives": candidates[1:],
            "measured": "2026-10-31, VM lab host"}


def sandbox_plan(decision: Dict[str, Any], task: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Turn a gate decision into a sandbox plan with a verifiable receipt."""
    d = (decision or {}).get("decision")
    if d not in ("sandbox", "ask", "deny", "allow"):
        raise ValueError("unknown decision: %r" % d)
    if d != "sandbox":
        return {"sandbox": False, "decision": d, "reason": "only the sandbox tier runs isolated"}
    pick = choose_runtime(task)
    receipt = {
        "decision": d,
        "decision_hash": (decision or {}).get("decision_hash"),
        "task": task or {},
        "runtime": pick.get("runtime"),
        "cost_ms": pick.get("cost_ms"),
        "reason": pick.get("reason"),
    }
    receipt["receipt_hash"] = hashlib.sha256(_canon(receipt).encode("utf-8")).hexdigest()
    return {"sandbox": bool(pick.get("runtime")), **receipt}


def available_runtimes() -> Dict[str, bool]:
    """What is actually installed on this host (not what the table claims)."""
    return {
        "docker": bool(shutil.which("docker")),
        "firecracker": bool(shutil.which("firecracker")),
        "gvisor": bool(shutil.which("runsc")),
        "podman": bool(shutil.which("podman")),
    }


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision runtime")
    ap.add_argument("--choose", action="store_true", help="pick a runtime for a task profile")
    ap.add_argument("--irreversible", action="store_true")
    ap.add_argument("--untrusted", action="store_true")
    ap.add_argument("--needs-gpu", action="store_true")
    ap.add_argument("--budget-ms", type=float)
    ap.add_argument("--check", action="store_true", help="what is installed on this host")
    a = ap.parse_args(argv)
    if a.check:
        print(json.dumps({"installed": available_runtimes(), "table": sorted(RUNTIMES)}, ensure_ascii=False))
        return 0
    task = {"irreversible": a.irreversible, "untrusted": a.untrusted,
            "needs_gpu": a.needs_gpu, "latency_budget_ms": a.budget_ms}
    print(json.dumps(choose_runtime(task), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
