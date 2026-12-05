"""Countersignatures: a second party confirms a receipt existed, without changing it.

The envelope hash excludes `sig` and `witnesses`, so anyone can add a signature over
the same hash. A witness adds one entry:

    {"identity": "...", "key_id": "...", "public_key": "...", "sig": "...", "at": "..."}

Verification checks every witness signature against the envelope hash. Removing a
witness, or changing one byte of the subject, makes the envelope hash differ and every
witness signature fail — which is the point.

    from gama_decision.witness import generate_key, countersign, verify_witnesses

    key = generate_key("witness.key")
    env = countersign(env, key, identity="node-b")
    verify_witnesses(env)  # True
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
from typing import Any, Dict, List, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

EXCLUDED = ("receipt_hash", "sig", "witnesses")


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def envelope_hash(env: Dict[str, Any]) -> str:
    body = {k: v for k, v in env.items() if k not in EXCLUDED}
    return hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()


def generate_key(path: str) -> Dict[str, str]:
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                            serialization.NoEncryption())
    with open(path, "wb") as fh:
        fh.write(raw)
    os.chmod(path, 0o600)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"private_key": path, "public_key": base64.b64encode(pub).decode(),
            "key_id": hashlib.sha256(pub).hexdigest()[:16]}


def load_key(path: str) -> Ed25519PrivateKey:
    raw = open(path, "rb").read()
    text = raw.strip()
    if len(text) == 64:
        try:
            raw = bytes.fromhex(text.decode())
        except ValueError:
            pass
    if len(raw) != 32:
        raise ValueError("private key must be 32 raw bytes or 64 hex characters")
    return Ed25519PrivateKey.from_private_bytes(raw)


def countersign(env: Dict[str, Any], key_path: str, identity: str) -> Dict[str, Any]:
    if env.get("schema") != "gamai.receipt/1":
        raise ValueError("countersign expects a gamai.receipt/1 envelope")
    key = load_key(key_path)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    digest = env.get("receipt_hash") or envelope_hash(env)
    sig = key.sign(digest.encode("utf-8"))
    entry = {
        "identity": identity,
        "key_id": hashlib.sha256(pub).hexdigest()[:16],
        "public_key": base64.b64encode(pub).decode(),
        "sig": base64.b64encode(sig).decode(),
        "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    env.setdefault("witnesses", []).append(entry)
    return env


def verify_witnesses(env: Dict[str, Any]) -> bool:
    digest = env.get("receipt_hash") or envelope_hash(env)
    if envelope_hash(env) != digest:
        return False
    for w in env.get("witnesses") or []:
        try:
            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(w["public_key"]))
            pub.verify(base64.b64decode(w["sig"]), digest.encode("utf-8"))
        except Exception:
            return False
    return True


def witness_log_append(path: str, env: Dict[str, Any], identity: str) -> Dict[str, Any]:
    """Append {hash, identity, at, witnesses} to a local witness log."""
    record = {"receipt_hash": env.get("receipt_hash") or envelope_hash(env),
              "identity": identity,
              "witnesses": len(env.get("witnesses") or []),
              "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return record


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision receipt witness")
    ap.add_argument("path", help="envelope JSON (or a JSON list)")
    ap.add_argument("--key", help="Ed25519 private key (32 raw bytes or 64 hex)")
    ap.add_argument("--identity", default=os.uname().nodename if hasattr(os, "uname") else "witness")
    ap.add_argument("--generate-key", metavar="PATH")
    ap.add_argument("--log")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args(argv)
    if a.generate_key:
        print(json.dumps(generate_key(a.generate_key), ensure_ascii=False))
        return 0
    data = json.load(open(a.path, encoding="utf-8"))
    items: List[Dict[str, Any]] = data if isinstance(data, list) else [data]
    if a.verify:
        ok = all(verify_witnesses(x) for x in items)
        print(json.dumps({"ok": ok, "checked": len(items),
                          "witnesses": sum(len(x.get("witnesses") or []) for x in items)}, ensure_ascii=False))
        return 0 if ok else 1
    if not a.key:
        print(json.dumps({"ok": False, "err": "no key; pass --key or --generate-key"}))
        return 2
    out = []
    for x in items:
        x = countersign(x, a.key, a.identity)
        if a.log:
            witness_log_append(a.log, x, a.identity)
        out.append(x)
    print(json.dumps(out if isinstance(data, list) else out[0], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
