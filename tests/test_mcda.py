#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for gama_decision.mcda (weighted scoring, sensitivity, falsifiers, CLI)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gama_decision import mcda


def base_decision():
    """The real portfolio case from examples/portfolio_90d.yaml (as a dict)."""
    return {
        "id": "portfolio_90d_2026-12-04",
        "title": "Portfolio 90d",
        "horizon_days": 90,
        "criteria": [
            {"id": "K1", "name": "Revenue 90d", "weight": 0.30},
            {"id": "K2", "name": "Close probability", "weight": 0.25},
            {"id": "K3", "name": "Proof per hour", "weight": 0.10},
            {"id": "K4", "name": "Repo leverage", "weight": 0.15},
            {"id": "K5", "name": "Strategic upside", "weight": 0.20},
        ],
        "options": [
            {"id": "A", "name": "Floor Copilot", "scores": {"K1": 3, "K2": 3, "K3": 3, "K4": 1, "K5": 2}},
            {"id": "B", "name": "Anna", "scores": {"K1": 2, "K2": 4, "K3": 4, "K4": 4, "K5": 5}},
            {"id": "C", "name": "Proofgate", "scores": {"K1": 2, "K2": 2, "K3": 5, "K4": 5, "K5": 4}},
            {"id": "D", "name": "Status quo", "scores": {"K1": 1, "K2": 2, "K3": 1, "K4": 2, "K5": 1}},
        ],
        "falsifiers": {
            "A": "fewer than 3 demos and 0 paid pilots in 30 days",
            "B": "no grant amount, deadline and deliverable format within 14 days",
            "C": "no pilot or price request from 10 CTOs within 45 days",
            "D": "no external user and no reproduced pass by day 90",
        },
    }


def two_by_two():
    """Minimal case with a known analytic break-even."""
    return {
        "id": "flip",
        "criteria": [
            {"id": "cash", "weight": 0.5},
            {"id": "proof", "weight": 0.5},
        ],
        "options": [
            {"id": "A", "scores": {"cash": 4, "proof": 1}},
            {"id": "B", "scores": {"cash": 1, "proof": 5}},
        ],
        "falsifiers": {"A": "no 2 paid pilots in 30 days", "B": "no demo booked by 2027-01-15"},
    }


class ValidateTest(unittest.TestCase):
    def test_valid_decision_has_no_errors(self):
        self.assertEqual(mcda.validate(base_decision()), [])

    def test_weight_sum_error(self):
        d = base_decision()
        d["criteria"][0]["weight"] = 0.20  # sum = 0.90
        errors = mcda.validate(d)
        self.assertTrue(any(e.startswith("E_WEIGHT_SUM") for e in errors), errors)

    def test_weight_sum_tolerance_is_one_e_minus_six(self):
        d = base_decision()
        d["criteria"][0]["weight"] = 0.30 + 5e-7
        self.assertEqual(mcda.validate(d), [])
        d["criteria"][0]["weight"] = 0.30 + 5e-6
        self.assertTrue(any(e.startswith("E_WEIGHT_SUM") for e in mcda.validate(d)))

    def test_nonpositive_weight_error(self):
        d = base_decision()
        d["criteria"][2]["weight"] = 0.0
        d["criteria"][0]["weight"] = 0.40
        errors = mcda.validate(d)
        self.assertTrue(any(e.startswith("E_WEIGHT_NONPOSITIVE") for e in errors), errors)

    def test_missing_score_error(self):
        d = base_decision()
        del d["options"][1]["scores"]["K3"]
        errors = mcda.validate(d)
        self.assertTrue(any("E_SCORE_MISSING" in e and "'B'" in e for e in errors), errors)

    def test_score_out_of_range_error(self):
        d = base_decision()
        d["options"][0]["scores"]["K1"] = 0
        d["options"][1]["scores"]["K2"] = 6
        errors = mcda.validate(d)
        self.assertTrue(any("E_SCORE_RANGE" in e and "'A'" in e for e in errors), errors)
        self.assertTrue(any("E_SCORE_RANGE" in e and "'B'" in e for e in errors), errors)

    def test_minimum_two_options(self):
        d = base_decision()
        d["options"] = d["options"][:1]
        self.assertTrue(any(e.startswith("E_OPTIONS_MIN") for e in mcda.validate(d)))

    def test_minimum_two_criteria(self):
        d = base_decision()
        d["criteria"] = d["criteria"][:1]
        self.assertTrue(any(e.startswith("E_CRITERIA_MIN") for e in mcda.validate(d)))

    def test_duplicate_ids_error(self):
        d = base_decision()
        d["criteria"][1]["id"] = "K1"
        d["options"][1]["id"] = "A"
        errors = mcda.validate(d)
        self.assertTrue(any(e.startswith("E_CRITERION_DUPLICATE") for e in errors), errors)
        self.assertTrue(any(e.startswith("E_OPTION_DUPLICATE") for e in errors), errors)

    def test_unknown_criterion_in_scores(self):
        d = base_decision()
        d["options"][0]["scores"]["K9"] = 3
        self.assertTrue(any(e.startswith("E_SCORE_UNKNOWN") for e in mcda.validate(d)))

    def test_missing_falsifier_error_only_when_required(self):
        d = base_decision()
        del d["falsifiers"]["C"]
        errors = mcda.validate(d)
        self.assertTrue(any("E_FALSIFIER_MISSING" in e and "'C'" in e for e in errors), errors)
        self.assertNotIn("E_FALSIFIER_MISSING", "".join(mcda.validate(d, require_falsifiers=False)))

    def test_score_does_not_require_falsifiers(self):
        d = base_decision()
        d["falsifiers"] = {}
        result = mcda.score(d)  # must not raise
        self.assertEqual(result["winner"], "B")


class ScoreTest(unittest.TestCase):
    def test_winner_and_margin_fixed_numbers(self):
        result = mcda.score(base_decision())
        self.assertEqual(result["winner"], "B")
        self.assertEqual(result["runner_up"], "C")
        self.assertAlmostEqual(result["margin"], 0.45, places=9)
        self.assertAlmostEqual(result["totals"]["B"], 3.60, places=9)
        self.assertAlmostEqual(result["totals"]["C"], 3.15, places=9)
        self.assertAlmostEqual(result["totals"]["A"], 2.50, places=9)
        self.assertAlmostEqual(result["totals"]["D"], 1.40, places=9)

    def test_ranking_order_and_gaps(self):
        result = mcda.score(base_decision())
        self.assertEqual([row["id"] for row in result["ranking"]], ["B", "C", "A", "D"])
        self.assertEqual([row["rank"] for row in result["ranking"]], [1, 2, 3, 4])
        self.assertAlmostEqual(result["ranking"][1]["gap_to_leader"], 0.45, places=9)
        self.assertAlmostEqual(result["ranking"][3]["gap_to_leader"], 2.20, places=9)

    def test_contributions_sum_to_total(self):
        result = mcda.score(base_decision())
        for option_id, parts in result["contributions"].items():
            total = sum(part["weighted"] for part in parts.values())
            self.assertAlmostEqual(total, result["totals"][option_id], places=9)

    def test_dominant_swing_is_largest_weighted_spread(self):
        result = mcda.score(base_decision())
        swings = {item["criterion"]: item["swing"] for item in result["criterion_swing"]}
        # K5: weight .20, spread 5-1=4 -> .80, the largest in this portfolio.
        self.assertAlmostEqual(swings["K5"], 0.80, places=9)
        self.assertEqual(result["dominant_criterion"], "K5")

    def test_min_direction_inverts_the_score(self):
        d = base_decision()
        d["criteria"][1]["direction"] = "min"  # K2, weight .25
        # A: .30*3 + .25*3 + .10*3 + .15*1 + .20*2 = 2.50  (K2 effective 3)
        # B: .60 + .25*2 + .40 + .60 + 1.00 = 3.10          (K2 effective 2)
        result = mcda.score(d)
        self.assertAlmostEqual(result["totals"]["B"], 3.10, places=9)
        self.assertEqual(result["contributions"]["B"]["K2"]["effective_score"], 2)
        self.assertEqual(result["contributions"]["B"]["K2"]["score"], 4)

    def test_tie_keeps_input_order(self):
        d = two_by_two()
        d["options"][1]["scores"] = {"cash": 4, "proof": 1}
        result = mcda.score(d)
        self.assertEqual(result["margin"], 0.0)
        self.assertEqual(result["winner"], "A")

    def test_score_raises_on_invalid_decision(self):
        d = base_decision()
        d["criteria"][0]["weight"] = 0.99
        with self.assertRaises(mcda.DecisionError):
            mcda.score(d)


class SensitivityTest(unittest.TestCase):
    def test_portfolio_is_robust_to_sampled_deltas(self):
        result = mcda.sensitivity(base_decision())
        self.assertTrue(result["robust"])
        self.assertEqual(result["flips"], [])
        self.assertEqual(len(result["criteria"]), 5)
        self.assertEqual(sum(len(c["trials"]) for c in result["criteria"]), 20)

    def test_flip_is_detected_and_named(self):
        result = mcda.sensitivity(two_by_two())
        self.assertFalse(result["robust"])
        flips = result["flips"]
        self.assertTrue(flips)
        proof_flip = [f for f in flips if f["criterion"] == "proof"][0]
        self.assertAlmostEqual(proof_flip["delta"], -0.1, places=9)
        self.assertEqual(proof_flip["winner"], "A")
        self.assertIn("flips at", result["summary"])
        self.assertIn("%+.2f" % flips[0]["delta"], result["summary"])

    def test_analytic_break_even_value(self):
        result = mcda.sensitivity(two_by_two())
        proof = [c for c in result["criteria"] if c["criterion"] == "proof"][0]
        point = proof["nearest_break_even"]
        self.assertEqual(point["direction"], "decrease")
        self.assertEqual(point["challenger"], "A")
        # delta* = (2.5 - 3.0) / ((-1 - 2.5) - (5 - 3.0)) / ... -> -1/14
        self.assertAlmostEqual(point["delta"], -1.0 / 14.0, places=9)
        self.assertAlmostEqual(point["new_weight"], 0.5 - 1.0 / 14.0, places=9)

    def test_break_even_increase_direction(self):
        result = mcda.sensitivity(two_by_two())
        cash = [c for c in result["criteria"] if c["criterion"] == "cash"][0]
        point = cash["break_even"]["increase"]
        self.assertIsNotNone(point)
        self.assertAlmostEqual(point["delta"], 1.0 / 14.0, places=9)
        self.assertEqual(point["challenger"], "A")

    def test_shift_is_skipped_when_weight_would_hit_zero(self):
        d = base_decision()
        d["criteria"][2]["weight"] = 0.05
        d["criteria"][0]["weight"] = 0.35
        result = mcda.sensitivity(d, deltas=(-0.2,))
        k3 = [c for c in result["criteria"] if c["criterion"] == "K3"][0]
        self.assertEqual(k3["trials"][0]["new_weight"], None)
        self.assertIn("skipped", k3["trials"][0])

    def test_weights_are_renormalized(self):
        result = mcda.sensitivity(two_by_two(), deltas=(-0.2, 0.1))
        # shift cash by +0.1 -> cash .6 and proof .4 (proof scaled by .8/.5)
        cash = [c for c in result["criteria"] if c["criterion"] == "cash"][0]
        proof = [c for c in result["criteria"] if c["criterion"] == "proof"][0]
        self.assertAlmostEqual(cash["trials"][1]["new_weight"], 0.6, places=9)
        self.assertAlmostEqual(proof["trials"][1]["new_weight"], 0.6, places=9)
        self.assertAlmostEqual(proof["trials"][0]["new_weight"], 0.3, places=9)

    def test_sensitivity_raises_on_invalid_decision(self):
        d = two_by_two()
        d["options"][0]["scores"]["cash"] = 9
        with self.assertRaises(mcda.DecisionError):
            mcda.sensitivity(d)


class FalsifyTest(unittest.TestCase):
    def test_number_or_date_is_testable(self):
        rows = {row["option_id"]: row for row in mcda.falsify(base_decision())}
        self.assertTrue(rows["A"]["testable"])  # "3 demos ... 30 days"
        self.assertTrue(rows["B"]["testable"])  # "14 days"
        self.assertTrue(rows["C"]["testable"])  # "10 CTOs ... 45 days"
        self.assertTrue(rows["D"]["testable"])  # "day 90"

    def test_date_counts_as_testable(self):
        d = two_by_two()
        d["falsifiers"] = {"A": "stop if no signature by 2027-01-15", "B": "keep going"}
        rows = {row["option_id"]: row for row in mcda.falsify(d)}
        self.assertTrue(rows["A"]["testable"])
        self.assertFalse(rows["B"]["testable"])

    def test_missing_falsifier_is_reported(self):
        d = base_decision()
        del d["falsifiers"]["B"]
        rows = {row["option_id"]: row for row in mcda.falsify(d)}
        self.assertFalse(rows["B"]["present"])
        self.assertFalse(rows["B"]["testable"])
        self.assertEqual(rows["B"]["falsifier"], "")

    def test_falsifier_text_is_preserved(self):
        rows = {row["option_id"]: row for row in mcda.falsify(base_decision())}
        self.assertIn("paid pilots", rows["A"]["falsifier"])


class DecideTest(unittest.TestCase):
    def test_decide_shape_and_winner(self):
        result = mcda.decide(base_decision())
        for key in ("ranking", "winner", "margin", "sensitivity_summary", "warnings",
                    "falsifiers", "flips", "valid"):
            self.assertIn(key, result)
        self.assertEqual(result["winner"], "B")
        self.assertAlmostEqual(result["margin"], 0.45, places=9)
        self.assertTrue(result["valid"])

    def test_warns_on_thin_margin_fixed_portfolio(self):
        result = mcda.decide(base_decision())
        self.assertTrue(any(w.startswith("thin margin") for w in result["warnings"]), result["warnings"])

    def test_warns_on_single_criterion_dependence(self):
        result = mcda.decide(base_decision())
        joined = " | ".join(result["warnings"])
        self.assertIn("single-criterion dependence", joined)
        self.assertIn("K2", joined)

    def test_warns_when_falsifier_has_no_number(self):
        d = base_decision()
        d["falsifiers"]["A"] = "stop when it feels wrong"
        result = mcda.decide(d)
        self.assertTrue(
            any("not mechanically testable" in w and "A" in w for w in result["warnings"]),
            result["warnings"],
        )
        self.assertFalse({f["option_id"]: f for f in result["falsifiers"]}["A"]["testable"])

    def test_missing_falsifier_lands_in_errors(self):
        d = base_decision()
        del d["falsifiers"]["D"]
        result = mcda.decide(d)
        self.assertFalse(result["valid"])
        self.assertTrue(any("'D'" in e for e in result["errors"]))
        self.assertTrue(any("no falsifier" in w.lower() for w in result["warnings"]))

    def test_decide_rejects_broken_scores(self):
        d = base_decision()
        del d["options"][0]["scores"]["K4"]
        with self.assertRaises(mcda.DecisionError):
            mcda.decide(d)


class CliTest(unittest.TestCase):
    def _run(self, *args):
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        return subprocess.run(
            [sys.executable, "-m", "gama_decision.mcda"] + list(args),
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )

    def _write(self, payload):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(payload, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_cli_score_json(self):
        path = self._write(base_decision())
        proc = self._run("score", "--input", path, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["winner"], "B")
        self.assertAlmostEqual(payload["margin"], 0.45, places=9)

    def test_cli_validate_json_ok(self):
        path = self._write(base_decision())
        proc = self._run("validate", "--input", path, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"valid": True, "errors": []})

    def test_cli_validate_invalid_exits_one(self):
        d = base_decision()
        d["criteria"][0]["weight"] = 0.5
        path = self._write(d)
        proc = self._run("validate", "--input", path, "--json")
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["valid"])
        self.assertTrue(any("E_WEIGHT_SUM" in e for e in payload["errors"]))

    def test_cli_example_json(self):
        proc = self._run("example", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(len(payload["options"]), 3)
        self.assertEqual(len(payload["criteria"]), 3)
        self.assertEqual(sum(c["weight"] for c in payload["criteria"]), 1.0)

    def test_cli_decide_json(self):
        path = self._write(base_decision())
        proc = self._run("decide", "--input", path, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["sensitivity_summary"])
        self.assertTrue(payload["warnings"])

    def test_cli_decide_human_output(self):
        path = self._write(base_decision())
        proc = self._run("decide", "--input", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Winner: B", proc.stdout)
        self.assertIn("Margin over runner-up: 0.4500", proc.stdout)
        self.assertIn("Falsifiers:", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_missing_file_fails_cleanly(self):
        proc = self._run("score", "--input", "/nonexistent/decision.json")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("ERROR", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_yaml_without_pyyaml_gives_instruction(self):
        with mock.patch.dict(sys.modules, {"yaml": None}):
            with self.assertRaises(mcda.DecisionError) as ctx:
                mcda._load_yaml("anything.yaml")
        self.assertIn("pip install pyyaml", str(ctx.exception))

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("yaml") is not None, "PyYAML not installed"
    )
    def test_real_portfolio_yaml(self):
        path = os.path.join(ROOT, "examples", "portfolio_90d.yaml")
        proc = self._run("score", "--input", path, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual([row["id"] for row in payload["ranking"]], ["B", "C", "A", "D"])
        self.assertAlmostEqual(payload["margin"], 0.45, places=9)


if __name__ == "__main__":
    unittest.main()
