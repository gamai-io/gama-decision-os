"""Tests for the retrieve -> judge -> decide -> receipt pipeline."""
import json

from gama_decision.pipeline import DecisionPipeline, build_question

POLICY = """
version: 1
default: allow
rules:
  - id: ask-big
    match: {tool: payments.send, amount_gt: 1000}
    decision: ask
"""


def policy(tmp_path):
    p = tmp_path / "policy.yaml"
    p.write_text(POLICY, encoding="utf-8")
    return str(p)


def test_without_judge_matches_gate(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path))
    out = pipe.decide("payments.send", {"amount": 5000})
    assert out["decision"] == "ask"
    assert out["judgment"] is None


def test_high_probability_allows(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: {"p": 0.95, "model": "jev"})
    out = pipe.decide("fs.read", {"path": "/var/log/x"}, context="read a log")
    assert out["decision"] == "allow"
    assert out["judgment"]["p"] == 0.95


def test_low_probability_denies(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: {"p": 0.05, "model": "jev"})
    out = pipe.decide("fs.read", {"path": "/var/log/x"}, context="read a log")
    assert out["decision"] == "deny"


def test_middle_probability_asks(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: {"p": 0.5, "model": "jev"})
    out = pipe.decide("fs.read", {"path": "/var/log/x"})
    assert out["decision"] == "ask"


def test_judge_cannot_loosen_a_deny(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: {"p": 0.99, "model": "jev"})
    out = pipe.decide("shell", {"command": "rm -rf /"}, context="clean up")
    assert out["decision"] == "deny"
    assert out["base_decision"] == "deny"


def test_judge_cannot_loosen_policy_ask(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: {"p": 0.99, "model": "jev"})
    out = pipe.decide("payments.send", {"amount": 5000})
    assert out["decision"] == "ask"


def test_receipt_verifies_and_detects_tampering(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: {"p": 0.7, "model": "jev"})
    out = pipe.decide("fs.read", {"path": "/etc/hosts"}, context="read hosts")
    assert pipe.verify(out) is True
    out["decision"] = "allow"
    assert pipe.verify(out) is False


def test_receipt_binds_judgment(tmp_path):
    a = DecisionPipeline(policy=policy(tmp_path), judge=lambda t: {"p": 0.7, "model": "jev"})
    b = DecisionPipeline(policy=policy(tmp_path), judge=lambda t: {"p": 0.9, "model": "jev"})
    ra = a.decide("fs.read", {"path": "/x"})
    rb = b.decide("fs.read", {"path": "/x"})
    assert ra["receipt_hash"] != rb["receipt_hash"]


def test_plain_float_judge_is_accepted(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text: 0.85)
    out = pipe.decide("fs.read", {"path": "/x"})
    assert out["decision"] == "allow" and out["judgment"]["p"] == 0.85


def test_bad_judge_outputs_raise(tmp_path):
    for bad in ({"no": "p"}, {"p": 1.5}, "text"):
        pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda text, b=bad: b)
        try:
            pipe.decide("fs.read", {"path": "/x"})
        except (ValueError, TypeError):
            continue
        raise AssertionError("bad judge output accepted: %r" % (bad,))


def test_thresholds_are_validated():
    try:
        DecisionPipeline(allow_at=0.3, deny_below=0.6)
    except ValueError:
        return
    raise AssertionError("invalid thresholds accepted")


def test_question_contains_context_and_passages():
    q = build_question("pay invoice 4471", ["passage one", "passage two"])
    assert "pay invoice 4471" in q and "P1:" in q and "P2:" in q


def test_log_entry_written(tmp_path):
    log = tmp_path / "decisions.jsonl"
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda t: {"p": 0.9, "model": "jev"},
                            log_path=str(log))
    pipe.decide("fs.read", {"path": "/x"}, context="read")
    lines = [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    assert lines and lines[0]["decision"] in ("allow", "ask", "deny", "sandbox")


def test_receipt_is_signed_when_key_given(tmp_path):
    key = b"k" * 32
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda t: {"p": 0.9, "model": "jev"}, key=key)
    out = pipe.decide("fs.read", {"path": "/x"})
    assert out["sig"] and pipe.verify(out, key=key)
    assert pipe.verify(out, key=b"w" * 32) is False


def test_receipt_chain_links_previous(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda t: {"p": 0.9, "model": "jev"})
    a = pipe.decide("fs.read", {"path": "/a"})
    b = pipe.decide("fs.read", {"path": "/b"})
    assert b["prev_receipt"] == a["receipt_hash"]


def test_unsigned_receipt_verifies_without_key(tmp_path):
    pipe = DecisionPipeline(policy=policy(tmp_path), judge=lambda t: {"p": 0.9, "model": "jev"})
    out = pipe.decide("fs.read", {"path": "/x"})
    assert "sig" not in out and pipe.verify(out) is True
