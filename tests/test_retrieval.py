"""Retrieval suggests; the gate decides. The prior must say how thin it is."""
import json

from gama_decision.retrieval import DecisionMemory, rrf

ENTRIES = [
    {"text": "pay invoice 4471 to Supplier 221", "decision": "ask", "decision_hash": "a" * 64, "tool": "payments.send"},
    {"text": "pay invoice 4472 to Supplier 221", "decision": "ask", "decision_hash": "b" * 64, "tool": "payments.send"},
    {"text": "pay invoice 9001 to Unknown Ltd", "decision": "deny", "decision_hash": "c" * 64, "tool": "payments.send"},
    {"text": "read the log file /var/log/syslog", "decision": "allow", "decision_hash": "d" * 64, "tool": "fs.read"},
    {"text": "delete all customer records", "decision": "deny", "decision_hash": "e" * 64, "tool": "sql"},
]


def memory():
    return DecisionMemory(ENTRIES)


def test_indexes_only_complete_rows():
    mem = DecisionMemory(ENTRIES + [{"text": ""}, {"decision": "ask"}])
    assert len(mem.entries) == 5


def test_similar_invoice_retrieves_payment_cases():
    out = memory().suggest("pay invoice 4473 to Supplier 221", k=3)
    assert out["similar"]
    assert out["prior"].get("ask", 0) >= 1


def test_unrelated_query_returns_no_history():
    out = memory().suggest("zzz qqq", k=3)
    assert out["similar"] == [] and out["reason"] == "no_history"


def test_prior_counts_and_strength():
    out = memory().suggest("pay invoice 4471 to Supplier 221", k=5)
    assert sum(out["prior"].values()) == len(out["similar"])
    assert 0 < out["strength"] <= 1


def test_confidence_is_low_for_small_samples():
    out = memory().suggest("pay invoice 4471 to Supplier 221", k=1)
    assert out["confidence"] == "low"


def test_rrf_merges_rankings():
    fused = rrf([[1, 2, 3], [3, 2, 1]])
    ids = [i for i, _ in fused]
    assert sorted(ids) == [1, 2, 3]
    assert all(score > 0 for _, score in fused)


def test_rrf_is_deterministic():
    assert rrf([[4, 1], [1, 4]]) == rrf([[4, 1], [1, 4]])


def test_near_misses_finds_conflicting_decisions():
    mem = DecisionMemory(ENTRIES + [{"text": "pay invoice 4471 to Supplier 221", "decision": "deny"}])
    misses = mem.near_misses()
    assert any("ask" in m["decisions"] and "deny" in m["decisions"] for m in misses)


def test_from_log_reads_jsonl(tmp_path):
    log = tmp_path / "d.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in ENTRIES), encoding="utf-8")
    mem = DecisionMemory.from_log(str(log))
    assert len(mem.entries) == 5


def test_missing_log_is_empty(tmp_path):
    mem = DecisionMemory.from_log(str(tmp_path / "nope.jsonl"))
    assert mem.entries == []


def test_1000_entries_under_50ms():
    import time
    rows = [{"text": "pay invoice %d to Supplier %d" % (i, i % 7), "decision": "ask"} for i in range(1000)]
    mem = DecisionMemory(rows)
    t0 = time.perf_counter()
    mem.suggest("pay invoice 42 to Supplier 3", k=5)
    assert (time.perf_counter() - t0) * 1000 < 50
