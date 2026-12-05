"""Latency of the MCP path, measured over a real stdio server.

`bench.py` measures the in-process gate. This module measures what a client
actually experiences: JSON-RPC over stdin/stdout to `gama-decision-mcp`,
one `tools/call` per request, unique inputs so the L0 cache cannot answer.

    python3 -m gama_decision.bench_mcp            # 200 calls
    gama-decision bench-mcp --n 1000
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

from .bench import percentiles


def _send(proc, obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()


def _read(proc):
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("server closed the pipe")
    return json.loads(line)


def run(n: int = 200) -> dict:
    exe = os.environ.get("GAMA_DECISION_MCP") or shutil.which("gama-decision-mcp")
    cmd = [exe] if exe else [sys.executable, "-m", "gama_decision.mcp_server"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, bufsize=1)
    try:
        _send(proc, {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                     "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "bench", "version": "1"}}})
        init = _read(proc)
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        lat = []
        for i in range(n):
            text = "bench request %d: summarise the note" % i
            t0 = time.perf_counter()
            _send(proc, {"jsonrpc": "2.0", "id": i + 1, "method": "tools/call",
                         "params": {"name": "gama_decide", "arguments": {"text": text}}})
            resp = _read(proc)
            lat.append((time.perf_counter() - t0) * 1000.0)
            if resp.get("error"):
                raise RuntimeError("call failed: %s" % resp["error"])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    p = percentiles(lat)
    total = sum(lat) / 1000.0
    return {
        "transport": "stdio",
        "server": init.get("result", {}).get("serverInfo", {}),
        "calls": len(lat),
        "p50_ms": round(p["p50_ms"], 4),
        "p95_ms": round(p["p95_ms"], 4),
        "p99_ms": round(p["p99_ms"], 4),
        "max_ms": round(p["max_ms"], 4),
        "calls_per_s": round(len(lat) / total, 1) if total else None,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gama-decision bench-mcp")
    ap.add_argument("--n", type=int, default=200)
    a = ap.parse_args(argv)
    print(json.dumps(run(a.n), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
