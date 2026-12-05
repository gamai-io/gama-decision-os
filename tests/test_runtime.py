"""The sandbox tier names a runtime and its measured cost."""
import pytest

from gama_decision.runtime import RUNTIMES, choose_runtime, sandbox_plan


def test_benign_task_gets_cheapest_runtime():
    # runc is cheaper than a bare process on the measured table (58.7 us vs 62.8 us)
    out = choose_runtime({})
    assert out["runtime"] == "runc"


def test_untrusted_task_avoids_namespace_only():
    out = choose_runtime({"untrusted": True})
    assert out["runtime"] in ("gvisor", "firecracker")
    assert out["isolation"] in ("user-space kernel", "microVM")


def test_irreversible_task_gets_microvm():
    out = choose_runtime({"irreversible": True})
    assert out["runtime"] == "firecracker"


def test_gpu_requirement_excludes_microvm_and_gvisor():
    out = choose_runtime({"irreversible": True, "needs_gpu": True})
    assert out["runtime"] is None and "no runtime" in out["reason"]


def test_budget_rejects_expensive_runtime():
    out = choose_runtime({"irreversible": True, "latency_budget_ms": 0.001})
    assert out["runtime"] is None and "budget" in out["reason"]


def test_sandbox_plan_only_for_sandbox_decision():
    assert sandbox_plan({"decision": "allow"})["sandbox"] is False
    out = sandbox_plan({"decision": "sandbox", "decision_hash": "a" * 64}, {"irreversible": True})
    assert out["sandbox"] is True and out["runtime"] == "firecracker"
    assert len(out["receipt_hash"]) == 64


def test_sandbox_plan_receipt_changes_with_task():
    a = sandbox_plan({"decision": "sandbox"}, {"untrusted": True})
    b = sandbox_plan({"decision": "sandbox"}, {"irreversible": True})
    assert a["receipt_hash"] != b["receipt_hash"]


def test_unknown_decision_raises():
    with pytest.raises(ValueError):
        sandbox_plan({"decision": "maybe"})


def test_table_has_the_measured_runtimes():
    assert set(RUNTIMES) == {"bare", "runc", "gvisor", "firecracker"}
    for r in RUNTIMES.values():
        assert len(r["ops_ns"]) == 4
