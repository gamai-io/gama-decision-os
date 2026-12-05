"""One envelope for every receipt kind, without rewriting the original."""
import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gama_decision.receipt_compat import SCHEMA, detect, unwrap, verify, wrap


def decision_receipt():
    return {"decision": "ask", "decision_hash": "a" * 64, "policy_hash": "b" * 64,
            "judgment": {"p": 0.7, "model": "jev"}, "receipt_hash": "c" * 64}


def effect_receipt():
    return {"within": True, "coverage": {"files": 2}, "receipt_hash": "d" * 64}


def sufficiency_receipt():
    return {"action": "answer", "passage_hashes": ["e" * 64], "receipt_hash": "f" * 64}


def test_detects_each_kind():
    assert detect(decision_receipt()) == "decision"
    assert detect(effect_receipt()) == "effect"
    assert detect(sufficiency_receipt()) == "sufficiency"


def test_wrap_keeps_subject_untouched():
    r = decision_receipt()
    env = wrap(r)
    assert env["schema"] == SCHEMA and env["subject"] == r
    assert env["hashes"]["decision"] == "a" * 64


def test_wrap_is_idempotent():
    env = wrap(decision_receipt())
    assert wrap(env) == env


def test_verify_detects_tampering():
    env = wrap(decision_receipt())
    assert verify(env) is True
    env["subject"]["decision"] = "allow"
    assert verify(env) is False


def test_unwrap_returns_original():
    r = decision_receipt()
    assert unwrap(wrap(r)) == r


def test_unknown_kind_raises():
    with pytest.raises(ValueError):
        wrap({"hello": "world"})


def test_signed_envelope_verifies_with_public_key():
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    r = decision_receipt()
    r["public_key"] = pub
    env = wrap(r)
    env["sig"] = base64.b64encode(key.sign(env["receipt_hash"].encode())).decode()
    assert verify(env, public_key=pub) is True
    assert verify(env, public_key=base64.b64encode(b"0" * 32).decode()) is False


def test_wrong_schema_fails():
    assert verify({"schema": "other/1"}) is False
