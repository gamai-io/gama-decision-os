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

try:  # cryptography >= 45
    from cryptography.hazmat.primitives.asymmetric import mldsa as _mldsa
except Exception:  # pragma: no cover
    _mldsa = None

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


def generate_pq_key(path: str) -> Dict[str, str]:
    """ML-DSA-65 key for a witness that must survive the post-quantum migration."""
    if _mldsa is None:
        raise RuntimeError("this cryptography build has no ML-DSA support")
    key = _mldsa.MLDSA65PrivateKey.generate()
    open(path, "wb").write(key.private_bytes(serialization.Encoding.PEM,
                                             serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
    os.chmod(path, 0o600)
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    pub_path = path + ".pub"
    open(pub_path, "wb").write(pub)
    return {"private": path, "public": pub_path}


def countersign(env: Dict[str, Any], key_path: str, identity: str,
                pq_key_path: Optional[str] = None) -> Dict[str, Any]:
    if env.get("schema") != "gamai.receipt/1":
        raise ValueError("countersign expects a gamai.receipt/1 envelope")
    key = load_key(key_path)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    digest = env.get("receipt_hash") or envelope_hash(env)
    sig = key.sign(digest.encode("utf-8"))
    entry = {
        "identity": identity,
        "alg": "ed25519",
        "key_id": hashlib.sha256(pub).hexdigest()[:16],
        "public_key": base64.b64encode(pub).decode(),
        "sig": base64.b64encode(sig).decode(),
        "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if pq_key_path:
        if _mldsa is None:
            raise RuntimeError("ML-DSA support is not available in this cryptography build")
        pq = serialization.load_pem_private_key(open(pq_key_path, "rb").read(), password=None)
        pq_sig = pq.sign(digest.encode("utf-8"))
        pq_pub = pq.public_key().public_bytes(serialization.Encoding.PEM,
                                              serialization.PublicFormat.SubjectPublicKeyInfo)
        entry.update({"alg": "ed25519+ml-dsa-65",
                      "pq_public_key": base64.b64encode(pq_pub).decode(),
                      "pq_sig": base64.b64encode(pq_sig).decode()})
    env.setdefault("witnesses", []).append(entry)
    return env


_ED25519_P = 2 ** 255 - 19


def _ed25519_pubkey_canonical(pub_raw: bytes) -> bool:
    """RFC 8032 section 5.1.3: reject y >= p and the negative-zero encodings (x = 0 with sign set).

    cryptography 50.0.0 accepts those encodings and re-serialises them unchanged, so without this
    check the same curve point in two byte strings would count as two distinct witnesses.
    """
    if not isinstance(pub_raw, (bytes, bytearray)) or len(pub_raw) != 32:
        return False
    n = int.from_bytes(pub_raw, "little")
    y = n & ((1 << 255) - 1)
    if y >= _ED25519_P:
        return False
    if (n >> 255) and y in (1, _ED25519_P - 1):
        return False
    return True


def verify_witnesses_for_digest(digest: str, witnesses: Any, min_witnesses: int = 1,
                                require_distinct_identities: bool = True) -> bool:
    """Check every witness signature over `digest`, and require at least `min_witnesses` distinct ones.

    Separate from the envelope check because a client may witness a bare receipt hash, where there is no
    envelope to recompute: the witnesses signed the digest, so the digest is what is verified.
    """
    if not isinstance(witnesses, list) or len(witnesses) < max(1, int(min_witnesses)):
        return False
    payload = digest.encode("utf-8")
    seen_keys = set()
    for w in witnesses:
        if not isinstance(w, dict):
            return False
        try:
            pub_raw = base64.b64decode(w["public_key"])
        except Exception:
            return False
        if not _ed25519_pubkey_canonical(pub_raw):
            return False
        try:
            pub = Ed25519PublicKey.from_public_bytes(pub_raw)
            pub.verify(base64.b64decode(w["sig"]), payload)
        except Exception:
            return False
        if require_distinct_identities:
            # distinctness is decided on the key material, not on a self-declared id; use the
            # canonical re-serialisation so a non-canonical encoding of the same point cannot
            # pass as a second key
            pub_canon = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            if pub_canon in seen_keys:
                return False
            seen_keys.add(pub_canon)
            kid = w.get("key_id")
            if kid not in (None, ""):
                want = hashlib.sha256(pub_raw).hexdigest()[:16]
                if str(kid) != want:
                    return False
        if w.get("pq_sig"):
            if _mldsa is None:
                return False
            try:
                pq_pub = serialization.load_pem_public_key(base64.b64decode(w["pq_public_key"]))
                pq_pub.verify(base64.b64decode(w["pq_sig"]), payload)
            except Exception:
                return False
    return True


def verify_witnesses(env: Dict[str, Any], min_witnesses: int = 1,
                     require_distinct_identities: bool = True) -> bool:
    """Check every witness signature, and require at least `min_witnesses` distinct ones.

    DUAL_WITNESS_V1 (2026-12-06): an envelope with an empty `witnesses` list used to pass, because the loop
    simply had nothing to check — a receipt that nobody had witnessed was reported as witnessed. The default
    is now one real witness, and a deployment that wants two independent signatures asks for two: a witness
    that is the same key twice is one witness, not two.
    """
    digest = env.get("receipt_hash") or envelope_hash(env)
    if envelope_hash(env) != digest:
        return False
    return verify_witnesses_for_digest(digest, env.get("witnesses") or [],
                                       min_witnesses=min_witnesses,
                                       require_distinct_identities=require_distinct_identities)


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
    ap.add_argument("--pq-key", help="ML-DSA-65 private key to countersign with as well")
    ap.add_argument("--generate-pq-key", metavar="PATH")
    ap.add_argument("--log")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args(argv)
    if a.generate_key:
        print(json.dumps(generate_key(a.generate_key), ensure_ascii=False))
        return 0
    if a.generate_pq_key:
        print(json.dumps(generate_pq_key(a.generate_pq_key), ensure_ascii=False))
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
        x = countersign(x, a.key, a.identity, pq_key_path=a.pq_key)
        if a.log:
            witness_log_append(a.log, x, a.identity)
        out.append(x)
    print(json.dumps(out if isinstance(data, list) else out[0], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
