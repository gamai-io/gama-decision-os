"""The synthetic benchmark must detect every labelled violation and cost something."""
from gama_decision.bench_effect import bench


def test_bench_detects_all_violations():
    out = bench(8)
    assert out["cases"] == 8
    assert out["violations"] == 4
    assert out["detection_rate"] == 1.0
    assert out["false_positives"] == 0


def test_bench_reports_overhead():
    out = bench(4)
    assert out["probe_p50_ms"] >= 0 and out["action_p50_ms"] >= 0
    assert out["overhead_ratio"] > 0
