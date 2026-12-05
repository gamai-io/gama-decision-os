"""Signed policies: the policy file becomes an artefact, not a text file.

A policy is canonicalised (sorted keys, no comments), hashed, signed with Ed25519,
and shipped with a small sidecar:

    policy.yaml            the rules
    policy.yaml.sig        {"alg":"ed25519","key_id":"...","public_key":"<b64>",
                            "policy_hash":"<sha256>","signature":"<b64>","signed_at":"..."}

Every decision then carries `policy_revision` (the first 12 hex of `policy_hash`),
so an auditor can tell which signed policy produced it without trusting the
machine that ran it.

    python3 -m gama_decision.policy_cli sign policy.yaml --key policy.key
    python3 -m gama_decision.policy_cli verify policy.yaml --sig policy.yaml.sig
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
from typing import Any, Dict, Optional, Tuple

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .policy import Policy, PolicyError, load_policy, parse_policy


def _canonical_policy(policy: Policy) -> bytes:
    """The exact bytes that get signed: rules, default and version, sorted."""
    def rule_match(r):
        raw = getattr(r, "raw_match", None)
        if isinstance(raw, dict):
            return raw
        return {
            "tools": getattr(r, "tools", None) or [],
            "tool_prefixes": getattr(r, "tool_prefixes", None) or [],
            "regexes": getattr(r, "regexes", None) or [],
            "path_prefixes": getattr(r, "path_prefixes", None) or [],
            "amounts": getattr(r, "amounts", None) or {},
        }

    body = {
        "version": getattr(policy, "version", None),
        "default": getattr(policy, "default", None),
        "rules": [
            {
                "id": r.id,
                "decision": r.decision,
                "reason": getattr(r, "reason", "") or "",
                "match": rule_match(r),
            }
            for r in getattr(policy, "rules", [])
        ],
    }
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def policy_digest(policy: Policy) -> str:
    return hashlib.sha256(_canonical_policy(policy)).hexdigest()


def _load_private_key(path: str) -> Ed25519PrivateKey:
    raw = open(path, "rb").read()
    text = raw.strip()
    if len(text) == 64:
        try:
            raw = bytes.fromhex(text.decode())
        except ValueError:
            pass
    if len(raw) != 32:
        raise PolicyError("private key must be 32 raw bytes or 64 hex characters, got %d" % len(raw))
    return Ed25519PrivateKey.from_private_bytes(raw)


def sign_policy(policy_path: str, key_path: str, out_path: Optional[str] = None,
                key_id: Optional[str] = None) -> Dict[str, Any]:
    policy = load_policy(policy_path)
    key = _load_private_key(key_path)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    digest = policy_digest(policy)
    sig = key.sign(_canonical_policy(policy))
    sidecar = {
        "alg": "ed25519",
        "key_id": key_id or hashlib.sha256(pub).hexdigest()[:16],
        "public_key": base64.b64encode(pub).decode(),
        "policy_hash": digest,
        "signature": base64.b64encode(sig).decode(),
        "signed_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file": os.path.basename(policy_path),
    }
    target = out_path or policy_path + ".sig"
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(sidecar, fh, indent=1, ensure_ascii=False)
    return sidecar


def verify_policy(policy_path: str, sig_path: Optional[str] = None,
                  public_key: Optional[str] = None) -> Dict[str, Any]:
    sig_path = sig_path or policy_path + ".sig"
    if not os.path.exists(sig_path):
        return {"ok": False, "err": "signature_missing", "sig": sig_path}
    sidecar = json.load(open(sig_path, encoding="utf-8"))
    if sidecar.get("alg") != "ed25519":
        return {"ok": False, "err": "unsupported_alg", "alg": sidecar.get("alg")}
    try:
        policy = load_policy(policy_path)
    except PolicyError as exc:
        return {"ok": False, "err": "policy_invalid", "detail": str(exc)}
    digest = policy_digest(policy)
    if digest != sidecar.get("policy_hash"):
        return {"ok": False, "err": "policy_changed", "expected": sidecar.get("policy_hash"), "got": digest}
    pub_b64 = public_key or sidecar.get("public_key")
    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64))
        pub.verify(base64.b64decode(sidecar["signature"]), _canonical_policy(policy))
    except Exception as exc:
        return {"ok": False, "err": "signature_invalid", "detail": str(exc)[:120]}
    return {"ok": True, "policy_hash": digest, "policy_revision": digest[:12],
            "key_id": sidecar.get("key_id"), "signed_at": sidecar.get("signed_at")}


def load_signed_policy(policy_path: str, sig_path: Optional[str] = None,
                       require: bool = True) -> Tuple[Policy, Dict[str, Any]]:
    """Load a policy only when its signature verifies (or when ``require`` is False)."""
    check = verify_policy(policy_path, sig_path)
    if not check.get("ok"):
        if require:
            raise PolicyError("policy signature rejected: %s" % check.get("err"))
        policy = load_policy(policy_path)
        return policy, {"ok": False, "err": check.get("err")}
    policy = load_policy(policy_path)
    try:
        policy.policy_hash = check["policy_hash"]
    except Exception:
        pass
    return policy, check
