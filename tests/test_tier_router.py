"""Tier router: a sandbox verdict becomes a backend that actually runs."""
import pytest

from gama_decision.tier_router import available, build_command, route, run_routed


def test_non_sandbox_is_not_routed():
    out = route({"decision": "allow"})
    assert out["sandbox"] is False


def test_route_reports_downgrade_when_isolation_missing():
    out = route({"decision": "sandbox"}, {"irreversible": True})
    if not available().get("firecracker"):
        assert out["downgraded"] is True and out["backend"]
    assert out["requested_isolation_rank"] == 4


def test_bwrap_command_disables_network():
    cmd = build_command({"backend": "bwrap"}, "echo hi")
    assert "--unshare-net" in cmd and cmd[-3:] == ["sh", "-c", "echo hi"]


def test_unavailable_backend_is_reported():
    out = run_routed({"backend": "firecracker", "available": False}, "echo hi")
    assert out["ok"] is False and out["err"] == "backend_unavailable"


@pytest.mark.skipif(not available().get("bwrap"), reason="bwrap not installed")
def test_bwrap_runs_and_returns_receipt():
    out = run_routed(route({"decision": "sandbox"}), "echo hello")
    assert out["ok"] is True and out["rc"] == 0
    assert len(out["stdout_sha256"]) == 64 and len(out["receipt_hash"]) == 64


@pytest.mark.skipif(not available().get("bwrap"), reason="bwrap not installed")
def test_bwrap_has_no_network():
    out = run_routed(route({"decision": "sandbox"}), "cat < /dev/null > /dev/tcp/1.1.1.1/80")
    assert out["ok"] is False


@pytest.mark.skipif(not available().get("bwrap"), reason="bwrap not installed")
def test_timeout_is_reported():
    out = run_routed(route({"decision": "sandbox"}), "sleep 5", timeout=1)
    assert out["timed_out"] is True and out["rc"] == 124
