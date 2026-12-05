# -*- coding: utf-8 -*-
"""Tests for the audit log (decision_log) and the latency benchmark (bench)."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gama_decision.bench import bench, percentiles
from gama_decision.decision_l0 import decide_request, decide_tool
from gama_decision.decision_log import (
    DecisionLog,
    canonical_json,
    entry_hash,
    log_decision,
    read_entries,
    verify_log,
)


class LogTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "audit.jsonl")

    def lines(self, path=None):
        with open(path or self.path, "r", encoding="utf-8") as handle:
            return [line for line in handle.read().split("\n") if line]


class TestDecisionLog(LogTestCase):
    def test_write_and_read_single_entry(self):
        log = DecisionLog(self.path)
        record = log.write({"decision": "deny", "tier": "IRREVERSIBLE", "latency_ms": 0.07})
        self.assertIsNone(record["prev_hash"])
        self.assertEqual(record["hash"], entry_hash(record))
        entries = read_entries(self.path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["decision"], "deny")
        self.assertIsNone(verify_log(self.path)["first_bad"])

    def test_two_entries_are_chained(self):
        log = DecisionLog(self.path)
        first = log.write({"decision": "allow", "tier": "READ"})
        second = log.write({"decision": "deny", "tier": "SEND"})
        self.assertEqual(second["prev_hash"], first["hash"])
        self.assertNotEqual(first["hash"], second["hash"])
        self.assertTrue(verify_log(self.path)["ok"])

    def test_rotation_creates_numbered_segment(self):
        log = DecisionLog(self.path, max_bytes=300, backups=3)
        for index in range(12):
            log.write({"decision": "allow", "tier": "READ", "i": index})
        self.assertTrue(os.path.exists(self.path + ".1"), "expected a rotated segment")
        self.assertGreaterEqual(len(self.lines(self.path + ".1")), 1)

    def test_verify_log_ok_across_rotated_segments(self):
        log = DecisionLog(self.path, max_bytes=300, backups=3)
        for index in range(12):
            log.write({"decision": "allow", "tier": "READ", "i": index})
        result = verify_log(self.path)
        self.assertTrue(result["ok"])
        self.assertGreater(result["segments"], 1)
        self.assertGreaterEqual(result["entries"], 1)

    def test_thread_safe_two_threads_one_hundred_writes(self):
        log = DecisionLog(self.path)
        errors = []

        def worker(tag):
            try:
                for index in range(100):
                    log.write({"decision": "allow", "tier": "READ", "tag": tag, "i": index})
            except Exception as exc:  # pragma: no cover - only on failure
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=("a",)), threading.Thread(target=worker, args=("b",))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        entries = read_entries(self.path)
        self.assertEqual(len(entries), 200)
        self.assertEqual(len({entry["hash"] for entry in entries}), 200)
        self.assertTrue(verify_log(self.path)["ok"])

    def test_verify_log_detects_modified_line(self):
        log = DecisionLog(self.path)
        log.write({"decision": "deny", "tier": "IRREVERSIBLE", "rule_id": "rm-recursive"})
        log.write({"decision": "allow", "tier": "READ"})

        raw = self.lines()
        tampered = raw[0].replace('"deny"', '"allow"')
        self.assertNotEqual(tampered, raw[0])
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(tampered + "\n" + raw[1] + "\n")

        result = verify_log(self.path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["first_bad"]["line"], 1)
        self.assertEqual(result["first_bad"]["reason"], "hash_mismatch")

    def test_verify_log_detects_deleted_middle_line(self):
        log = DecisionLog(self.path)
        for index in range(3):
            log.write({"decision": "allow", "tier": "READ", "i": index})
        raw = self.lines()
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(raw[0] + "\n" + raw[2] + "\n")
        result = verify_log(self.path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["first_bad"]["reason"], "chain_mismatch")

    def test_verify_log_detects_whitespace_edit(self):
        log = DecisionLog(self.path)
        log.write({"decision": "allow", "tier": "READ"})
        line = self.lines()[0].replace('"decision":', '"decision": ')
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(line + "\n")
        result = verify_log(self.path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["first_bad"]["reason"], "non_canonical_line")

    def test_verify_log_missing_file_is_ok_and_empty(self):
        result = verify_log(self.path)
        self.assertTrue(result["ok"])
        self.assertEqual(result["entries"], 0)
        self.assertIsNone(result["first_bad"])

    def test_verify_log_tolerates_garbage_json(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("not json\n")
        result = verify_log(self.path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["first_bad"]["reason"], "invalid_json")


class TestLogDecision(LogTestCase):
    def test_extracts_envelope_fields_without_arguments(self):
        env = decide_request("rm -rf /")
        env["cmd"] = "rm -rf / --no-preserve-root"
        env["sql"] = "SELECT secret FROM tajna"
        env["filePath"] = "/root/.ssh/id_rsa"
        record = log_decision(env, tool="shell", path=self.path)

        self.assertEqual(record["decision"], "deny")
        self.assertEqual(record["tier"], "IRREVERSIBLE")
        self.assertEqual(record["rule_id"], "rm-recursive")
        self.assertEqual(record["tool"], "shell")
        self.assertIsNone(record["policy_version"])
        self.assertEqual(record["decision_hash"], env["decision_hash"])
        self.assertEqual(record["latency_ms"], env["latency_ms"])

        blob = open(self.path, "r", encoding="utf-8").read()
        self.assertNotIn("no-preserve-root", blob)
        self.assertNotIn("SELECT secret", blob)
        self.assertNotIn("/root/.ssh", blob)

    def test_args_hash_is_the_only_argument_fingerprint(self):
        env = decide_request("ls -la")
        secret = "TOPSECRET-9f8e7d6c"
        record = log_decision(env, tool="shell", args_hash=entry_hash({"cmd": secret}), path=self.path)
        self.assertEqual(len(record["args_sha256"]), 64)
        self.assertNotIn(secret, open(self.path, "r", encoding="utf-8").read())

        # The same arguments hash to the same fingerprint, different ones do not.
        second = log_decision(env, tool="shell", args_hash=entry_hash({"cmd": secret}), path=self.path)
        self.assertEqual(second["args_sha256"], record["args_sha256"])
        third = log_decision(env, tool="shell", args_hash=entry_hash({"cmd": "other"}), path=self.path)
        self.assertNotEqual(third["args_sha256"], record["args_sha256"])

    def test_tool_gate_decision_can_be_logged(self):
        gate = decide_tool("mail", {"to": "x@y.z", "body": "hi"}, {"tier": "READ"})
        record = log_decision(gate, tool="mail", path=self.path)
        self.assertEqual(record["decision"], "deny")
        self.assertEqual(record["tier"], "SEND")
        self.assertTrue(verify_log(self.path)["ok"])

    def test_env_path_is_used_when_path_is_omitted(self):
        env = decide_request("provjeri stanje diska")
        old = os.environ.get("GAMA_DECISION_LOG")
        os.environ["GAMA_DECISION_LOG"] = self.path
        try:
            log_decision(env)
        finally:
            if old is None:
                del os.environ["GAMA_DECISION_LOG"]
            else:
                os.environ["GAMA_DECISION_LOG"] = old
        self.assertTrue(os.path.exists(self.path))
        self.assertEqual(verify_log(self.path)["entries"], 1)


class TestBench(unittest.TestCase):
    def test_percentiles_are_monotonic(self):
        row = percentiles([0.5, 1.0, 2.0, 10.0, 20.0] * 20)
        self.assertLessEqual(row["p50_ms"], row["p95_ms"])
        self.assertLessEqual(row["p95_ms"], row["p99_ms"])
        self.assertLessEqual(row["p99_ms"], row["max_ms"])
        self.assertEqual(row["max_ms"], 20.0)

    def test_percentiles_empty(self):
        row = percentiles([])
        self.assertEqual(row["p50_ms"], 0.0)
        self.assertEqual(row["max_ms"], 0.0)

    def test_bench_reports_both_gates_with_ordered_percentiles(self):
        report = bench(300, include_cached=False)
        self.assertEqual(report["n"], 300)
        for gate in ("decide_request", "decide_tool"):
            row = report[gate]
            self.assertEqual(row["n"], 300)
            self.assertGreater(row["p50_ms"], 0.0)
            self.assertLess(row["p50_ms"], row["p95_ms"])
            self.assertLessEqual(row["p95_ms"], row["p99_ms"])
            self.assertLessEqual(row["p99_ms"], row["max_ms"])
            self.assertGreater(row["calls_per_s"], 0.0)
        self.assertIn("decide_request_cached", bench(50))

    def test_bench_n_100_is_fast(self):
        started = time.perf_counter()
        report = bench(100, include_cached=False)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0, "100 calls per gate should finish well under 5 s")
        self.assertEqual(report["decide_request"]["n"], 100)
        self.assertEqual(report["decide_tool"]["n"], 100)

    def test_bench_rejects_non_positive_n(self):
        with self.assertRaises(ValueError):
            bench(0)

    def test_bench_numbers_are_serialisable(self):
        report = bench(50, include_cached=False)
        blob = json.dumps(report, sort_keys=True)
        self.assertIn("decide_request", blob)
        self.assertEqual(json.loads(blob)["n"], 50)


class TestCanonicalForm(unittest.TestCase):
    def test_canonical_json_is_stable(self):
        a = canonical_json({"b": 1, "a": [2, None]})
        b = canonical_json({"a": [2, None], "b": 1})
        self.assertEqual(a, b)
        self.assertEqual(a, '{"a":[2,null],"b":1}')


if __name__ == "__main__":
    unittest.main()
