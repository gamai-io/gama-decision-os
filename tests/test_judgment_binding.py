"""A probabilistic judge (any model) is bound into the hash, never into decision_hash."""
from gama_decision.policy import bound_hash, evaluate_with_policy, load_policy

POLICY = """
version: 1
default: allow
rules:
  - id: ask-big
    match: {tool: payments.send, amount_gt: 1000}
    decision: ask
"""


def test_bound_hash_changes_with_judgment():
    a = bound_hash("a" * 64, "b" * 64)
    b = bound_hash("a" * 64, "b" * 64, {"p": 0.82, "model": "jev"})
    c = bound_hash("a" * 64, "b" * 64, {"p": 0.83, "model": "jev"})
    assert a != b and b != c


def test_bound_hash_is_stable_for_same_judgment():
    j = {"p": 0.82, "model": "jev", "label": "yes"}
    assert bound_hash("a" * 64, "b" * 64, j) == bound_hash("a" * 64, "b" * 64, dict(j))


def test_evaluate_with_policy_keeps_decision_hash_and_reports_judgment(tmp_path):
    p = tmp_path / "policy.yaml"
    p.write_text(POLICY, encoding="utf-8")
    pol = load_policy(p)
    without = evaluate_with_policy("payments.send", {"amount": 5000}, {}, pol)
    with_j = evaluate_with_policy("payments.send", {"amount": 5000}, {}, pol,
                                  judgment={"p": 0.61, "model": "jev"})
    assert without["decision_hash"] == with_j["decision_hash"]
    assert without["bound_hash"] != with_j["bound_hash"]
    assert with_j["judgment"]["p"] == 0.61


def test_judgment_does_not_loosen_a_deny(tmp_path):
    p = tmp_path / "policy.yaml"
    p.write_text(POLICY, encoding="utf-8")
    pol = load_policy(p)
    out = evaluate_with_policy("shell", {"command": "rm -rf /"}, {}, pol,
                               judgment={"p": 0.99, "model": "jev"})
    assert out["decision"] == "deny"
