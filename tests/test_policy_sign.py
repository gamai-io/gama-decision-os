"""Signed policies: sign, verify, refuse tampering, carry the revision."""
import json
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gama_decision.pipeline import DecisionPipeline
from gama_decision.policy import PolicyError
from gama_decision.policy_sign import load_signed_policy, sign_policy, verify_policy

POLICY = """
version: 1
default: allow
rules:
  - id: ask-big
    match: {tool: payments.send, amount_gt: 1000}
    decision: ask
"""


@pytest.fixture()
def signed(tmp_path):
    key = Ed25519PrivateKey.generate()
    kp = tmp_path / "policy.key"
    kp.write_bytes(key.private_bytes(serialization.Encoding.Raw,
                                     serialization.PrivateFormat.Raw,
                                     serialization.NoEncryption()))
    pol = tmp_path / "policy.yaml"
    pol.write_text(POLICY, encoding="utf-8")
    side = sign_policy(str(pol), str(kp))
    return pol, kp, side


def test_sign_then_verify(signed):
    pol, _, side = signed
    out = verify_policy(str(pol))
    assert out["ok"] and out["policy_hash"] == side["policy_hash"]
    assert out["policy_revision"] == side["policy_hash"][:12]


def test_tampered_policy_is_rejected(signed):
    pol, _, _ = signed
    pol.write_text(POLICY.replace("amount_gt: 1000", "amount_gt: 100000"), encoding="utf-8")
    out = verify_policy(str(pol))
    assert out["ok"] is False and out["err"] == "policy_changed"


def test_tampered_signature_is_rejected(signed):
    pol, _, _ = signed
    sig_path = str(pol) + ".sig"
    side = json.load(open(sig_path))
    side["signature"] = side["signature"][:-4] + "AAAA"
    json.dump(side, open(sig_path, "w"))
    out = verify_policy(str(pol))
    assert out["ok"] is False and out["err"] == "signature_invalid"


def test_missing_sidecar_is_rejected(signed):
    pol, _, _ = signed
    os.remove(str(pol) + ".sig")
    assert verify_policy(str(pol))["err"] == "signature_missing"


def test_load_signed_policy_refuses_unsigned(signed, tmp_path):
    pol, _, _ = signed
    os.remove(str(pol) + ".sig")
    with pytest.raises(PolicyError):
        load_signed_policy(str(pol))
    policy, meta = load_signed_policy(str(pol), require=False)
    assert meta["ok"] is False and policy is not None


def test_receipt_carries_policy_revision(signed):
    pol, _, side = signed
    policy, meta = load_signed_policy(str(pol))
    pipe = DecisionPipeline(policy=policy, judge=lambda t: {"p": 0.9, "model": "jev"})
    out = pipe.decide("payments.send", {"amount": 5000})
    assert out["policy_revision"] == side["policy_hash"][:12]
    assert pipe.verify(out) is True
