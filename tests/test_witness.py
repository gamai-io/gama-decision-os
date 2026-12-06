"""A witness signs the same hash; changing anything breaks every signature."""
import json

import pytest

from gama_decision.receipt_compat import verify, wrap
from gama_decision.witness import (countersign, generate_key, verify_witnesses,
                                   witness_log_append)


def envelope():
    return wrap({"decision": "ask", "decision_hash": "a" * 64, "policy_hash": "b" * 64,
                 "judgment": {"p": 0.7}, "receipt_hash": "c" * 64})


def test_single_witness_verifies(tmp_path):
    k = generate_key(str(tmp_path / "w.key"))
    env = countersign(envelope(), str(tmp_path / "w.key"), "node-b")
    assert verify_witnesses(env) is True
    assert env["witnesses"][0]["identity"] == "node-b"
    assert env["witnesses"][0]["key_id"] == k["key_id"]


def test_two_witnesses_both_verify(tmp_path):
    generate_key(str(tmp_path / "a.key")); generate_key(str(tmp_path / "b.key"))
    env = countersign(envelope(), str(tmp_path / "a.key"), "node-a")
    env = countersign(env, str(tmp_path / "b.key"), "node-b")
    assert verify_witnesses(env) is True and len(env["witnesses"]) == 2


def test_tampered_subject_breaks_witnesses(tmp_path):
    generate_key(str(tmp_path / "w.key"))
    env = countersign(envelope(), str(tmp_path / "w.key"), "node-b")
    env["subject"]["decision"] = "allow"
    assert verify_witnesses(env) is False


def test_tampered_witness_signature_fails(tmp_path):
    generate_key(str(tmp_path / "w.key"))
    env = countersign(envelope(), str(tmp_path / "w.key"), "node-b")
    env["witnesses"][0]["sig"] = env["witnesses"][0]["sig"][:-4] + "AAAA"
    assert verify_witnesses(env) is False


def test_witness_does_not_change_envelope_verification(tmp_path):
    generate_key(str(tmp_path / "w.key"))
    env = countersign(envelope(), str(tmp_path / "w.key"), "node-b")
    assert verify(env) is True


def test_envelope_hash_stable_across_witnesses(tmp_path):
    generate_key(str(tmp_path / "a.key")); generate_key(str(tmp_path / "b.key"))
    env = envelope()
    h0 = env["receipt_hash"]
    env = countersign(env, str(tmp_path / "a.key"), "node-a")
    env = countersign(env, str(tmp_path / "b.key"), "node-b")
    assert env["receipt_hash"] == h0


def test_log_append(tmp_path):
    generate_key(str(tmp_path / "w.key"))
    log = tmp_path / "witness.jsonl"
    env = countersign(envelope(), str(tmp_path / "w.key"), "node-b")
    witness_log_append(str(log), env, "node-b")
    rows = [json.loads(l) for l in log.read_text().splitlines()]
    assert rows and rows[0]["receipt_hash"] == env["receipt_hash"]


def test_countersign_requires_envelope(tmp_path):
    generate_key(str(tmp_path / "w.key"))
    with pytest.raises(ValueError):
        countersign({"decision": "ask"}, str(tmp_path / "w.key"), "x")


def test_pq_witness_verifies_and_tamper_fails(tmp_path):
    from gama_decision.witness import generate_pq_key
    generate_key(str(tmp_path / "w.key"))
    generate_pq_key(str(tmp_path / "w.pq"))
    env = countersign(envelope(), str(tmp_path / "w.key"), "node-pq",
                      pq_key_path=str(tmp_path / "w.pq"))
    entry = env["witnesses"][0]
    assert entry["alg"] == "ed25519+ml-dsa-65" and entry.get("pq_sig")
    assert verify_witnesses(env) is True
    env["witnesses"][0]["pq_sig"] = entry["pq_sig"][:-4] + "AAAA"
    assert verify_witnesses(env) is False


def test_missing_pq_key_raises(tmp_path):
    import pytest
    generate_key(str(tmp_path / "w.key"))
    env = countersign(envelope(), str(tmp_path / "w.key"), "x")
    with pytest.raises(Exception):
        countersign(env, str(tmp_path / "w.key"), "y", pq_key_path=str(tmp_path / "nope.pq"))
