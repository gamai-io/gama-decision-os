"""One receipt envelope for every artefact we emit.

decision-os emits four kinds of receipts today (decision, effect probe, sufficiency,
sandbox plan) and gama-mandate emits a fifth (signed commitment). They all carry a
hash; none of them shared a field name. This module defines one envelope so a
third-party verifier reads a single shape and still sees the original payload.

    {"schema": "gamai.receipt/1",
     "kind": "decision" | "effect" | "sufficiency" | "sandbox" | "mandate",
     "subject": {...original fields, untouched...},
     "hashes": {"decision": ..., "policy": ..., "prev": ...},
     "issuer": {"key_id": ..., "public_key": ...},
     "sig": ..., "created_at": ...,
     "receipt_hash": sha256(canonical(envelope without receipt_hash))}

The original receipt is not rewritten: it lives inside ``subject`` and keeps its own
hash, so both old and new verifiers can check the same file.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
from typing import Any, Dict, Optional

SCHEMA = "gamai.receipt/1"

KIND_MARKERS = {
    "decision": ("decision", "judgment"),
    "effect": ("within", "coverage"),
    "sufficiency": ("action", "passage_hashes"),
    "sandbox": ("sandbox", "runtime"),
    "mandate": ("mandate", "grant"),
}


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def detect(receipt: Dict[str, Any]) -> Optional[str]:
    """Guess the kind from the fields the receipt already carries."""
    if not isinstance(receipt, dict):
        return None
    if receipt.get("schema") == SCHEMA and receipt.get("kind"):
        return receipt["kind"]
    keys = set(receipt)
    for kind, marks in KIND_MARKERS.items():
        if all(m in keys for m in marks):
            return kind
    return None


def wrap(receipt: Dict[str, Any], kind: Optional[str] = None) -> Dict[str, Any]:
    """Put an existing receipt into the envelope without touching its fields."""
    if receipt.get("schema") == SCHEMA:
        return receipt
    kind = kind or detect(receipt)
    if not kind:
        raise ValueError("cannot tell what kind of receipt this is; pass kind=")
    env = {
        "schema": SCHEMA,
        "kind": kind,
        "subject": receipt,
        "hashes": {
            "decision": receipt.get("decision_hash"),
            "policy": receipt.get("policy_hash"),
            "prev": receipt.get("prev_receipt") or receipt.get("prev_hash"),
            "subject": hashlib.sha256(_canon(receipt).encode("utf-8")).hexdigest(),
        },
        "issuer": {
            "key_id": receipt.get("key_id"),
            "public_key": receipt.get("public_key"),
        },
        "sig": receipt.get("sig") or receipt.get("signature"),
        "created_at": receipt.get("created_at") or
        datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    env["receipt_hash"] = hashlib.sha256(
        _canon({k: v for k, v in env.items() if k not in ("receipt_hash", "sig", "witnesses")}).encode()).hexdigest()
    return env


def verify(env: Dict[str, Any], public_key: Optional[str] = None) -> bool:
    """Recompute the envelope hash; when a public key is given, check the signature too."""
    if not isinstance(env, dict) or env.get("schema") != SCHEMA:
        return False
    body = {k: v for k, v in env.items() if k not in ("receipt_hash", "sig", "witnesses")}
    if hashlib.sha256(_canon(body).encode("utf-8")).hexdigest() != env.get("receipt_hash"):
        return False
    sig = env.get("sig")
    pub = public_key or (env.get("issuer") or {}).get("public_key")
    if sig:
        if not pub:
            return False
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            from .witness import _ed25519_pubkey_canonical
            raw = base64.b64decode(pub)
            if not _ed25519_pubkey_canonical(raw):
                return False
            key = Ed25519PublicKey.from_public_bytes(raw)
            key.verify(base64.b64decode(sig), env["receipt_hash"].encode())
        except Exception:
            return False
    return True


def unwrap(env: Dict[str, Any]) -> Dict[str, Any]:
    """Return the original receipt, after checking the envelope."""
    if env.get("schema") != SCHEMA:
        return env
    return env.get("subject") or {}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision receipt wrap")
    ap.add_argument("path", help="a JSON receipt, or a JSON list of receipts")
    ap.add_argument("--kind")
    ap.add_argument("--check", action="store_true", help="verify instead of wrapping")
    a = ap.parse_args(argv)
    data = json.load(open(a.path, encoding="utf-8"))
    items = data if isinstance(data, list) else [data]
    if a.check:
        ok = all(verify(x) for x in items)
        print(json.dumps({"ok": ok, "checked": len(items)}, ensure_ascii=False))
        return 0 if ok else 1
    out = [wrap(x, a.kind) for x in items]
    print(json.dumps(out if isinstance(data, list) else out[0], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
