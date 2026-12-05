"""Tier router: a `sandbox` verdict becomes a concrete backend, with a measured run.

`runtime.py` picks a backend from the measured table. This module checks what is
actually installed, builds the command line, runs it, and returns the evidence:
exit code, stdout hash, wall time and which isolation was used.

    from gama_decision.tier_router import route, run_routed

    plan = route({"decision": "sandbox"}, {"irreversible": True})
    out = run_routed(plan, "echo hello")
    out["backend"]     # "bwrap" (or "gvisor", "firecracker", "docker" when installed)
    out["stdout_sha256"]

A missing backend is reported as ``available: false`` with the reason; nothing is
silently upgraded or downgraded without saying so in the plan.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from typing import Any, Dict, Optional

ISOLATION = {
    "bwrap": "namespace + no network (bubblewrap)",
    "gvisor": "user-space kernel (runsc)",
    "firecracker": "microVM",
    "docker": "namespace (runc via docker)",
}


def available() -> Dict[str, bool]:
    return {
        "bwrap": bool(shutil.which("bwrap")),
        "gvisor": bool(shutil.which("runsc")),
        "firecracker": bool(shutil.which("firecracker")),
        "docker": bool(shutil.which("docker")),
    }


def _rank(name: str) -> int:
    return {"docker": 1, "bwrap": 2, "gvisor": 3, "firecracker": 4}[name]


def route(decision: Dict[str, Any], task: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    d = (decision or {}).get("decision")
    if d != "sandbox":
        return {"sandbox": False, "decision": d, "reason": "only the sandbox tier runs isolated"}
    t = task or {}
    need = 2
    if t.get("irreversible"):
        need = 4
    elif t.get("untrusted"):
        need = 3

    have = available()
    order = [n for n in ("firecracker", "gvisor", "bwrap", "docker") if have[n]]
    for name in order:
        if _rank(name) >= need:
            return {"sandbox": True, "backend": name, "isolation": ISOLATION[name],
                    "available": True, "requested_isolation_rank": need,
                    "reason": "meets the requested isolation"}
    fallback = order[0] if order else None
    return {"sandbox": True, "backend": fallback, "isolation": ISOLATION.get(fallback) if fallback else None,
            "available": bool(fallback), "requested_isolation_rank": need,
            "downgraded": bool(fallback) and _rank(fallback) < need,
            "reason": "no backend meets the requested isolation; using the strongest installed one"
                      if fallback else "no sandbox backend is installed"}


def build_command(plan: Dict[str, Any], command: str, workdir: str = "/tmp",
                  image: str = "alpine:3.20") -> Optional[list]:
    b = plan.get("backend")
    if b == "bwrap":
        return ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                "--unshare-net", "--unshare-pid", "--die-with-parent",
                "--chdir", workdir, "--", "sh", "-c", command]
    if b == "gvisor":
        return ["runsc", "--network=none", "run", "--rm", "alpine", "sh", "-c", command]
    if b == "docker":
        return ["docker", "run", "--rm", "--network", "none", "-v", workdir + ":" + workdir,
                "-w", workdir, image, "sh", "-c", command]
    if b == "firecracker":
        return None  # needs a kernel + rootfs; the plan carries the choice, execution is out of scope
    return None


def run_routed(plan: Dict[str, Any], command: str, workdir: str = "/tmp",
               timeout: int = 30, image: str = "alpine:3.20") -> Dict[str, Any]:
    if not plan.get("available"):
        return {"ok": False, "err": "backend_unavailable", "plan": plan}
    cmd = build_command(plan, command, workdir=workdir, image=image)
    if not cmd:
        return {"ok": False, "err": "execution_not_supported_for_backend", "plan": plan}
    t0 = time.perf_counter()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, out, err = p.returncode, p.stdout, p.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        rc, out, err = 124, (exc.stdout or ""), (exc.stderr or "")
        timed_out = True
    ms = (time.perf_counter() - t0) * 1000.0
    receipt = {
        "ok": rc == 0 and not timed_out,
        "backend": plan.get("backend"),
        "isolation": plan.get("isolation"),
        "rc": rc,
        "timed_out": timed_out,
        "ms": round(ms, 3),
        "stdout_sha256": hashlib.sha256((out or "").encode()).hexdigest(),
        "stdout_bytes": len(out or ""),
        "stderr_head": (err or "")[:200],
        "command_sha256": hashlib.sha256(command.encode()).hexdigest(),
    }
    receipt["receipt_hash"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return receipt


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision tier")
    ap.add_argument("--command", help="run this command in the routed backend")
    ap.add_argument("--irreversible", action="store_true")
    ap.add_argument("--untrusted", action="store_true")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--check", action="store_true", help="which backends are installed")
    a = ap.parse_args(argv)
    if a.check:
        print(json.dumps({"installed": available(), "isolation": ISOLATION}, ensure_ascii=False))
        return 0
    task = {"irreversible": a.irreversible, "untrusted": a.untrusted}
    plan = route({"decision": "sandbox"}, task)
    if not a.command:
        print(json.dumps(plan, ensure_ascii=False))
        return 0
    print(json.dumps(run_routed(plan, a.command, timeout=a.timeout), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
