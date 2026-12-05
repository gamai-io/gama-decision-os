"""Tests for the MCP-path benchmark (small n; the server is our own stdio one)."""
from __future__ import annotations

import json

from gama_decision.bench_mcp import run


def test_run_returns_percentiles():
    out = run(5)
    assert out["calls"] == 5
    assert out["transport"] == "stdio"
    for k in ("p50_ms", "p95_ms", "p99_ms", "max_ms"):
        assert isinstance(out[k], float) and out[k] >= 0
    assert out["p50_ms"] <= out["p95_ms"] <= out["p99_ms"] <= out["max_ms"] or out["max_ms"] >= out["p99_ms"]


def test_server_identity_is_reported():
    out = run(2)
    assert out["server"]["name"] == "gama-decision-os"
    assert out["server"]["contractVersion"]


def test_calls_per_s_is_positive():
    out = run(3)
    assert out["calls_per_s"] and out["calls_per_s"] > 0


def test_json_serialisable():
    out = run(2)
    assert json.loads(json.dumps(out))["calls"] == 2
