"""A threshold is only as good as the judge's calibration."""
import json

from gama_decision.judge_calibration import calibrate, reliability


def make(p, y, n):
    return [(p, y)] * n


def test_perfect_calibration_is_trustworthy():
    rows = make(0.0, 0, 100) + make(0.5, 0, 50) + make(0.5, 1, 50) + make(1.0, 1, 100)
    out = calibrate(rows)
    assert out["trustworthy"] is True and out["ece"] < 0.05


def test_overconfidence_is_caught():
    # says 0.95, right 60% of the time
    rows = make(0.95, 1, 60) + make(0.95, 0, 40) + make(0.6, 1, 30) + make(0.6, 0, 30) + make(0.2, 0, 40) + make(0.2, 1, 10)
    out = calibrate(rows)
    assert out["ece"] > 0.1 and out["trustworthy"] is False
    assert "miscalibrated" in out["verdict"]


def test_too_few_samples_refuses():
    out = calibrate(make(0.9, 1, 10))
    assert out["trustworthy"] is False and "few samples" in out["verdict"]


def test_collapsed_probabilities_refuse():
    out = calibrate(make(0.5, 1, 60) + make(0.5, 0, 40))
    assert out["trustworthy"] is False and "collapse" in out["verdict"]


def test_brier_bounds():
    out = calibrate(make(1.0, 1, 10) + make(0.0, 0, 10))
    assert out["brier"] == 0.0


def test_reliability_bins_sum_to_n():
    rows = make(0.1, 0, 5) + make(0.9, 1, 7)
    bins = reliability(rows)
    assert sum(b["n"] for b in bins) == 12


def test_accepts_bool_and_string_outcomes():
    out = calibrate([{"p": 0.9, "y": True}, {"p": 0.1, "y": "no"}])
    assert out["n"] == 2


def test_bad_probability_raises():
    try:
        calibrate([{"p": 1.4, "y": 1}])
    except ValueError:
        return
    raise AssertionError("out-of-range probability accepted")


def test_cli_reads_jsonl(tmp_path):
    import subprocess, sys
    f = tmp_path / "d.jsonl"
    lines = [{"p": 0.9, "y": 1}] * 30 + [{"p": 0.9, "y": 0}] * 5 + [{"p": 0.1, "y": 0}] * 30
    f.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "gama_decision.judge_calibration", str(f)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode in (0, 1) and '"ece"' in r.stdout
