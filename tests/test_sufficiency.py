"""Answer / clarify / abstain, with a receipt that names the evidence."""
import pytest

from gama_decision.sufficiency import AnswerGate

Q = "What is the notice period in the contract?"
P = ["The contract may be terminated with 30 days written notice."]


def gate(p, **kw):
    return AnswerGate(judge=lambda text: {"p": p, "model": "jev"}, **kw)


def test_confident_evidence_answers():
    out = gate(0.93).check(Q, P)
    assert out["action"] == "answer" and out["judgment"]["p"] == 0.93


def test_thin_evidence_clarifies():
    out = gate(0.6).check(Q, P)
    assert out["action"] == "clarify"


def test_weak_evidence_abstains():
    out = gate(0.1).check(Q, P)
    assert out["action"] == "abstain"


def test_no_candidates_abstains_without_calling_judge():
    called = {"n": 0}

    def judge(text):
        called["n"] += 1
        return {"p": 0.99}

    out = AnswerGate(judge=judge).check(Q, [])
    assert out["action"] == "abstain" and out["reason"] == "no_candidates"
    assert called["n"] == 0


def test_min_passages_is_enforced():
    out = AnswerGate(judge=lambda t: {"p": 0.99}, min_passages=2).check(Q, P)
    assert out["action"] == "abstain"


def test_receipt_verifies_and_detects_tampering():
    g = gate(0.93)
    out = g.check(Q, P)
    assert g.verify(out) is True
    out["action"] = "abstain"
    assert g.verify(out) is False


def test_passage_hashes_are_stable_and_ordered():
    a = gate(0.9).check(Q, ["one", "two"])
    b = gate(0.9).check(Q, ["one", "two"])
    assert a["passage_hashes"] == b["passage_hashes"] and len(a["passage_hashes"]) == 2


def test_different_evidence_changes_receipt():
    a = gate(0.9).check(Q, ["one"])
    b = gate(0.9).check(Q, ["two"])
    assert a["receipt_hash"] != b["receipt_hash"]


def test_thresholds_validated():
    with pytest.raises(ValueError):
        AnswerGate(judge=lambda t: 0.5, answer_at=0.3, abstain_below=0.6)


def test_bad_probability_raises():
    with pytest.raises(ValueError):
        AnswerGate(judge=lambda t: {"p": 1.7}).check(Q, P)


def test_float_judge_accepted():
    out = AnswerGate(judge=lambda t: 0.85).check(Q, P)
    assert out["action"] == "answer" and out["judgment"]["model"] == "unknown"
