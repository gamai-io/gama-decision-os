#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for gama_decision.ledger (hash chain, resolve, stats, verify, CLI)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gama_decision import ledger, mcda


TS1 = "2026-01-01T00:00:00Z"
TS2 = "2026-03-01T00:00:00Z"
TS3 = "2026-06-01T00:00:00Z"


def decision(did="D1"):
    return {
        "id": did,
        "title": did,
        "criteria": [{"id": "a", "weight": 0.5}, {"id": "b", "weight": 0.5}],
        "options": [
            {"id": "X", "scores": {"a": 5, "b": 1}},
            {"id": "Y", "scores": {"a": 1, "b": 5}},
        ],
        "falsifiers": {"X": "no 2 paid pilots in 30 days", "Y": "no signed deal by 2027-01-15"},
    }


def result(did="D1", margin=0.6, winner="X"):
    other = "Y" if winner == "X" else "X"
    return {
        "decision_id": did,
        "winner": winner,
        "margin": margin,
        "ranking": [
            {"rank": 1, "id": winner, "name": winner, "score": 3.0, "gap_to_leader": 0.0},
            {"rank": 2, "id": other, "name": other, "score": 3.0 - margin, "gap_to_leader": margin},
        ],
        "falsifiers": [
            {"option_id": "X", "falsifier": "no 2 paid pilots in 30 days"},
            {"option_id": "Y", "falsifier": "no signed deal by 2027-01-15"},
        ],
        "contributions": {
            "X": {"a": {"weight": 0.5}, "b": {"weight": 0.5}},
            "Y": {"a": {"weight": 0.5}, "b": {"weight": 0.5}},
        },
    }


def read_lines(path):
    with open(path, "r", encoding="utf-8") as handle:
        return [line for line in handle.read().split("\n") if line]


class LedgerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "decisions.jsonl")

    def log_one(self, did="D1", margin=0.6, ts=TS1):
        return ledger.log(decision(did), result(did, margin), path=self.path, ts=ts)


class TestLogAndChain(LedgerTestCase):
    def test_first_record_has_null_prev_and_valid_hash(self):
        record = self.log_one()
        self.assertIsNone(record["prev_sha256"])
        self.assertEqual(record["sha256"], ledger._seal(record))
        self.assertEqual(record["winner"], "X")
        self.assertEqual(record["margin"], 0.6)

    def test_record_has_all_contract_fields(self):
        record = self.log_one()
        for key in (
            "id",
            "ts_utc",
            "input_sha256",
            "ranking",
            "winner",
            "margin",
            "options",
            "criteria_weights",
            "falsifiers",
            "note",
            "prev_sha256",
            "sha256",
        ):
            self.assertIn(key, record, key)
        self.assertEqual(record["criteria_weights"], {"a": 0.5, "b": 0.5})
        self.assertEqual(record["options"], [{"id": "X", "name": "X"}, {"id": "Y", "name": "Y"}])

    def test_three_records_chain_and_verify(self):
        first = ledger.log(decision("D1"), result("D1"), path=self.path, ts=TS1)
        second = ledger.log(decision("D2"), result("D2"), path=self.path, ts=TS2)
        third = ledger.log(decision("D3"), result("D3"), path=self.path, ts=TS3)
        self.assertEqual(second["prev_sha256"], first["sha256"])
        self.assertEqual(third["prev_sha256"], second["sha256"])
        self.assertEqual(ledger.verify_chain(self.path), (True, None))
        self.assertEqual(len(ledger.read_records(self.path)), 3)

    def test_input_sha256_is_stable_for_same_input(self):
        first = self.log_one("D1")
        second = self.log_one("D1")
        self.assertEqual(first["input_sha256"], second["input_sha256"])
        self.assertNotEqual(first["sha256"], second["sha256"])

    def test_input_sha256_changes_with_scores(self):
        first = self.log_one("D1")
        changed = decision("D1")
        changed["options"][0]["scores"]["a"] = 4
        second = ledger.log(changed, result("D1"), path=self.path, ts=TS2)
        self.assertNotEqual(first["input_sha256"], second["input_sha256"])

    def test_log_accepts_result_only(self):
        res = mcda.decide(decision("R1"))
        record = ledger.log(res, path=self.path, ts=TS1)
        self.assertEqual(record["id"], "R1")
        self.assertEqual(record["winner"], res["winner"])
        self.assertEqual(record["falsifiers"]["X"], "no 2 paid pilots in 30 days")

    def test_log_auto_decides_when_result_missing(self):
        record = ledger.log(decision("AUTO"), path=self.path, ts=TS1)
        expected = mcda.decide(decision("AUTO"))
        self.assertEqual(record["winner"], expected["winner"])
        self.assertEqual(record["margin"], expected["margin"])

    def test_log_uses_env_path(self):
        env_path = os.path.join(self.tmp.name, "env.jsonl")
        with mock.patch.dict(os.environ, {"GAMA_DECISION_LEDGER": env_path}):
            record = ledger.log(decision("E1"), result("E1"), ts=TS1)
        self.assertTrue(os.path.exists(env_path))
        self.assertEqual(record["id"], "E1")
        self.assertEqual(ledger.verify_chain(env_path)[0], True)

    def test_log_defaults_to_decisions_jsonl_in_cwd(self):
        old = os.getcwd()
        os.chdir(self.tmp.name)
        try:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GAMA_DECISION_LEDGER", None)
                ledger.log(decision("CWD"), result("CWD"), ts=TS1)
        finally:
            os.chdir(old)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "decisions.jsonl")))

    def test_log_rejects_missing_result_fields(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.log(decision("D1"), {"winner": "X"}, path=self.path)

    def test_append_fixes_missing_trailing_newline(self):
        self.log_one("D1")
        with open(self.path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n"))
        ledger.log(decision("D2"), result("D2"), path=self.path, ts=TS2)
        self.assertEqual(ledger.verify_chain(self.path), (True, None))
        self.assertEqual(len(ledger.read_records(self.path)), 2)


class TestVerifyChain(LedgerTestCase):
    def test_empty_and_missing_files_are_ok(self):
        empty = os.path.join(self.tmp.name, "empty.jsonl")
        open(empty, "w").close()
        self.assertEqual(ledger.verify_chain(empty), (True, None))
        self.assertEqual(ledger.verify_chain(os.path.join(self.tmp.name, "nope.jsonl")), (True, None))

    def test_single_byte_tamper_is_detected(self):
        self.log_one("D1")
        with open(self.path, "rb") as handle:
            data = bytearray(handle.read())
        index = data.index(b'"X"')
        data[index + 1 : index + 2] = b"Z"
        with open(self.path, "wb") as handle:
            handle.write(bytes(data))

        ok, violation = ledger.verify_chain(self.path)
        self.assertFalse(ok)
        self.assertEqual(violation["reason"], "hash_mismatch")
        with self.assertRaises(ledger.LedgerError):
            ledger.read_records(self.path)

    def test_whitespace_tamper_is_detected(self):
        self.log_one("D1")
        with open(self.path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text.replace("{", "{ ", 1))
        ok, violation = ledger.verify_chain(self.path)
        self.assertFalse(ok)
        self.assertEqual(violation["reason"], "non_canonical_line")

    def test_reordered_records_break_the_chain(self):
        self.log_one("D1")
        ledger.log(decision("D2"), result("D2"), path=self.path, ts=TS2)
        lines = read_lines(self.path)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(lines[1] + "\n" + lines[0] + "\n")
        ok, violation = ledger.verify_chain(self.path)
        self.assertFalse(ok)
        self.assertEqual(violation["reason"], "chain_mismatch")
        self.assertEqual(violation["line"], 1)

    def test_deleted_middle_record_breaks_the_chain(self):
        self.log_one("D1")
        ledger.log(decision("D2"), result("D2"), path=self.path, ts=TS2)
        ledger.log(decision("D3"), result("D3"), path=self.path, ts=TS3)
        lines = read_lines(self.path)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(lines[0] + "\n" + lines[2] + "\n")
        ok, violation = ledger.verify_chain(self.path)
        self.assertFalse(ok)
        self.assertEqual(violation["reason"], "chain_mismatch")

    def test_non_utf8_is_reported_not_crashed(self):
        with open(self.path, "wb") as handle:
            handle.write(b'{"id":"\xff"}\n')
        ok, violation = ledger.verify_chain(self.path)
        self.assertFalse(ok)
        self.assertEqual(violation["reason"], "invalid_utf8")
        self.assertEqual(violation["line"], 1)
        with self.assertRaises(ledger.LedgerError):
            ledger.read_records(self.path)
        with self.assertRaises(ledger.LedgerError):
            ledger.stats(self.path)

    def test_append_refuses_a_tampered_ledger(self):
        self.log_one("D1")
        with open(self.path, "rb") as handle:
            data = bytearray(handle.read())
        index = data.index(b'"X"')
        data[index + 1 : index + 2] = b"Z"
        with open(self.path, "wb") as handle:
            handle.write(bytes(data))
        with self.assertRaises(ledger.LedgerError):
            ledger.log(decision("D2"), result("D2"), path=self.path)


class TestResolve(LedgerTestCase):
    def test_resolve_appends_without_touching_original(self):
        first = self.log_one("D1")
        with open(self.path, "rb") as handle:
            before = handle.read()

        record = ledger.resolve(
            "D1", "X", "verified", evidence="contract #123", path=self.path, ts=TS2
        )

        with open(self.path, "rb") as handle:
            after = handle.read()
        self.assertTrue(after.startswith(before))
        self.assertGreater(len(after), len(before))
        self.assertEqual(ledger.read_records(self.path)[0]["sha256"], first["sha256"])
        self.assertEqual(record["type"], "resolution")
        self.assertEqual(record["decision_id"], "D1")
        self.assertEqual(record["option_id"], "X")
        self.assertEqual(record["decision_sha256"], first["sha256"])
        self.assertTrue(record["is_winner"])
        self.assertFalse(record["fired"])
        self.assertEqual(record["outcome"], "verified")
        self.assertEqual(record["evidence_sha256"], ledger._sha256_text("contract #123"))
        self.assertEqual(ledger.verify_chain(self.path), (True, None))

    def test_rejected_outcome_fires_the_falsifier(self):
        self.log_one("D1")
        record = ledger.resolve("D1", "X", "rejected", evidence="0 pilots", path=self.path, ts=TS2)
        self.assertTrue(record["fired"])
        self.assertEqual(record["falsifier"], "no 2 paid pilots in 30 days")

    def test_unknown_outcome_does_not_fire(self):
        self.log_one("D1")
        record = ledger.resolve("D1", "X", "unknown", path=self.path, ts=TS2)
        self.assertFalse(record["fired"])
        self.assertIsNone(record["evidence_sha256"])

    def test_resolution_ids_increment(self):
        self.log_one("D1")
        first = ledger.resolve("D1", "X", "verified", path=self.path, ts=TS2)
        second = ledger.resolve("D1", "Y", "rejected", path=self.path, ts=TS3)
        self.assertEqual(first["id"], "D1:res:1")
        self.assertEqual(second["id"], "D1:res:2")

    def test_resolve_unknown_decision_raises(self):
        self.log_one("D1")
        with self.assertRaises(ledger.LedgerError):
            ledger.resolve("NOPE", "X", "verified", path=self.path)

    def test_resolve_unknown_option_raises(self):
        self.log_one("D1")
        with self.assertRaises(ledger.LedgerError):
            ledger.resolve("D1", "Z", "verified", path=self.path)

    def test_resolve_invalid_outcome_raises(self):
        self.log_one("D1")
        with self.assertRaises(ledger.LedgerError):
            ledger.resolve("D1", "X", "maybe", path=self.path)


class TestStats(LedgerTestCase):
    def _seed(self):
        # 4 thin margins (< 0.5): 3 confirmed, 1 rejected.
        thin = [("T1", 0.10, "verified"), ("T2", 0.20, "verified"),
                ("T3", 0.30, "verified"), ("T4", 0.40, "rejected")]
        # 2 wide margins (>= 0.5): 1 confirmed, 1 rejected.
        wide = [("W1", 0.60, "verified"), ("W2", 0.90, "rejected")]
        for did, margin, outcome in thin + wide:
            ledger.log(decision(did), result(did, margin), path=self.path, ts=TS1)
            ledger.resolve(did, "X", outcome, path=self.path, ts=TS2)

    def test_calibration_on_fixed_numbers(self):
        self._seed()
        payload = ledger.stats(self.path, now=datetime(2026, 12, 4, tzinfo=timezone.utc))
        self.assertEqual(payload["total_decisions"], 6)
        self.assertEqual(payload["resolved_decisions"], 6)
        self.assertEqual(payload["unresolved_decisions"], 0)

        thin = payload["calibration"]["thin"]
        self.assertEqual(thin["decisions"], 4)
        self.assertEqual(thin["confirmed"], 3)
        self.assertEqual(thin["rejected"], 1)
        self.assertEqual(thin["confirm_rate"], 0.75)

        wide = payload["calibration"]["wide"]
        self.assertEqual(wide["decisions"], 2)
        self.assertEqual(wide["confirmed"], 1)
        self.assertEqual(wide["rejected"], 1)
        self.assertEqual(wide["confirm_rate"], 0.5)

        self.assertEqual(payload["calibration"]["all"]["confirm_rate"], 0.666667)

    def test_margin_exactly_threshold_counts_as_wide(self):
        ledger.log(decision("EQ"), result("EQ", 0.5), path=self.path, ts=TS1)
        ledger.resolve("EQ", "X", "verified", path=self.path, ts=TS2)
        payload = ledger.stats(self.path, now=datetime(2026, 12, 4, tzinfo=timezone.utc))
        self.assertEqual(payload["calibration"]["thin"]["decisions"], 0)
        self.assertEqual(payload["calibration"]["wide"]["decisions"], 1)

    def test_per_decision_status_confirmed_rejected_pending(self):
        ledger.log(decision("C"), result("C", 0.6), path=self.path, ts=TS1)
        ledger.log(decision("R"), result("R", 0.6), path=self.path, ts=TS1)
        ledger.log(decision("P"), result("P", 0.6), path=self.path, ts=TS1)
        ledger.resolve("C", "X", "verified", path=self.path, ts=TS2)
        ledger.resolve("R", "X", "rejected", path=self.path, ts=TS2)
        payload = ledger.stats(self.path, now=datetime(2026, 12, 4, tzinfo=timezone.utc))
        by_id = {item["id"]: item for item in payload["decisions"]}
        self.assertEqual(by_id["C"]["status"], "confirmed")
        self.assertTrue(by_id["C"]["confirmed"])
        self.assertEqual(by_id["R"]["status"], "rejected")
        self.assertFalse(by_id["R"]["confirmed"])
        self.assertEqual(by_id["P"]["status"], "pending")
        self.assertIsNone(by_id["P"]["confirmed"])
        self.assertEqual(payload["resolved_decisions"], 2)
        self.assertEqual(payload["unresolved_decisions"], 1)

    def test_losing_option_resolution_does_not_confirm_winner(self):
        self.log_one("D1")
        ledger.resolve("D1", "Y", "rejected", path=self.path, ts=TS2)
        payload = ledger.stats(self.path, now=datetime(2026, 12, 4, tzinfo=timezone.utc))
        item = payload["decisions"][0]
        self.assertEqual(item["status"], "pending")
        self.assertEqual(item["resolutions"], 1)

    def test_stale_unresolved_only(self):
        ledger.log(decision("OLD"), result("OLD", 0.6), path=self.path, ts=TS1)
        ledger.log(decision("NEW"), result("NEW", 0.6), path=self.path, ts="2026-12-01T00:00:00Z")
        ledger.log(decision("DONE"), result("DONE", 0.6), path=self.path, ts=TS1)
        ledger.resolve("DONE", "X", "verified", path=self.path, ts=TS2)
        payload = ledger.stats(
            self.path,
            stale_days=90,
            now=datetime(2026, 12, 4, tzinfo=timezone.utc),
        )
        self.assertEqual([row["id"] for row in payload["stale"]], ["OLD"])
        self.assertGreater(payload["stale"][0]["age_days"], 90)

    def test_empty_ledger_stats(self):
        empty = os.path.join(self.tmp.name, "empty.jsonl")
        open(empty, "w").close()
        payload = ledger.stats(empty, now=datetime(2026, 12, 4, tzinfo=timezone.utc))
        self.assertEqual(payload["total_decisions"], 0)
        self.assertEqual(payload["resolved_decisions"], 0)
        self.assertIsNone(payload["calibration"]["thin"]["confirm_rate"])
        self.assertEqual(payload["stale"], [])


class TestCli(LedgerTestCase):
    def _run(self, *args):
        env = dict(os.environ)
        env.pop("GAMA_DECISION_LEDGER", None)
        return subprocess.run(
            [sys.executable, "-m", "gama_decision.ledger"] + list(args),
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )

    def _write_json(self, name, payload):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        return path

    def test_cli_log_resolve_stats_verify(self):
        decision_file = self._write_json("decision.json", decision("CLI"))

        logged = self._run("log", "--input", decision_file, "--ledger", self.path, "--json")
        self.assertEqual(logged.returncode, 0, logged.stderr)
        record = json.loads(logged.stdout)
        self.assertEqual(record["id"], "CLI")

        resolved_file = self._write_json(
            "resolution.json",
            {"decision_id": "CLI", "option_id": "X", "outcome": "verified",
             "evidence": "signed 2026-12-10"},
        )
        resolved = self._run("resolve", "--input", resolved_file, "--ledger", self.path, "--json")
        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        self.assertEqual(json.loads(resolved.stdout)["outcome"], "verified")

        stats = self._run("stats", "--ledger", self.path, "--json")
        self.assertEqual(stats.returncode, 0, stats.stderr)
        payload = json.loads(stats.stdout)
        self.assertEqual(payload["decisions"][0]["status"], "confirmed")

        verify = self._run("verify", "--ledger", self.path, "--json")
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertTrue(json.loads(verify.stdout)["ok"])

    def test_cli_resolve_with_flags_and_input_alias(self):
        decision_file = self._write_json("decision.json", decision("FLAGS"))
        self._run("log", "--input", decision_file, "--ledger", self.path, "--json")
        resolved = self._run(
            "resolve", "--decision-id", "FLAGS", "--option", "X",
            "--outcome", "rejected", "--evidence", "0 pilots",
            "--ledger", self.path, "--json",
        )
        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        self.assertTrue(json.loads(resolved.stdout)["fired"])

        stats = self._run("stats", "--input", self.path, "--json")
        self.assertEqual(stats.returncode, 0, stats.stderr)

        verify = self._run("verify", "--input", self.path, "--json")
        self.assertEqual(verify.returncode, 0, verify.stderr)

    def test_cli_verify_fails_on_tamper(self):
        decision_file = self._write_json("decision.json", decision("CLI"))
        self._run("log", "--input", decision_file, "--ledger", self.path, "--json")
        with open(self.path, "rb") as handle:
            data = bytearray(handle.read())
        index = data.index(b'"X"')
        data[index + 1 : index + 2] = b"Z"
        with open(self.path, "wb") as handle:
            handle.write(bytes(data))

        verify = self._run("verify", "--ledger", self.path, "--json")
        self.assertEqual(verify.returncode, 1)
        payload = json.loads(verify.stdout)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["first_violation"] is None)

    def test_cli_log_error_returns_nonzero(self):
        bad = self._write_json("bad.json", {"id": "BAD", "criteria": [], "options": []})
        result = self._run("log", "--input", bad, "--ledger", self.path, "--json")
        self.assertEqual(result.returncode, 1)

    def test_cli_resolve_missing_fields_returns_nonzero(self):
        result = self._run("resolve", "--ledger", self.path, "--json")
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
