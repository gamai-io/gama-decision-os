"""`gama-decision receipt verify|chain` — offline verification of a receipt file."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .pipeline import DecisionPipeline
from .receipt_compat import main as compat_main
from .receipt_compat import verify as verify_envelope
from .witness import main as witness_main
from .witness import verify_witnesses


def _load(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else [data]


def _verify_item(pipe, r, key):
    """Envelopes (schema gamai.receipt/1): hash + Ed25519 issuer signature, and the witness
    rule when a `witnesses` field is present. Legacy receipts: pipeline.verify (hash + HMAC)."""
    if isinstance(r, dict) and r.get("schema") == "gamai.receipt/1":
        if not verify_envelope(r):
            return False
        if "witnesses" in r and not verify_witnesses(r):
            return False
        return True
    return pipe.verify(r, key=key)


def _cmd_verify(args) -> int:
    key = (args.key or os.environ.get("GAMA_RECEIPT_KEY") or "").encode() or None
    pipe = DecisionPipeline(judge=None, key=key)
    items = _load(args.path)
    bad = [i for i, r in enumerate(items, 1) if not _verify_item(pipe, r, key)]
    print(json.dumps({"ok": not bad, "checked": len(items), "bad": bad}, ensure_ascii=False))
    return 0 if not bad else 1


def _cmd_chain(args) -> int:
    key = (args.key or os.environ.get("GAMA_RECEIPT_KEY") or "").encode() or None
    pipe = DecisionPipeline(judge=None, key=key)
    items = _load(args.path)
    prev = None
    broken = None
    for i, r in enumerate(items, 1):
        if not _verify_item(pipe, r, key):
            broken = {"index": i, "reason": "receipt_hash_or_sig"}
            break
        if r.get("prev_receipt") != prev and prev is not None:
            broken = {"index": i, "reason": "chain", "expected": prev, "got": r.get("prev_receipt")}
            break
        prev = r.get("receipt_hash")
    print(json.dumps({"ok": broken is None, "entries": len(items), "first_bad": broken}, ensure_ascii=False))
    return 0 if broken is None else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gama-decision receipt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="recompute receipt_hash (and HMAC when present)")
    v.add_argument("path"); v.add_argument("--key")
    v.set_defaults(fn=_cmd_verify)
    w = sub.add_parser("wrap", help="put receipts into the gamai.receipt/1 envelope")
    w.add_argument("path"); w.add_argument("--kind"); w.add_argument("--check", action="store_true")
    w.set_defaults(fn=lambda a: compat_main(([a.path] + (["--kind", a.kind] if a.kind else []) + (["--check"] if a.check else []))))

    ws = sub.add_parser("witness", help="countersign an envelope, or verify witnesses")
    ws.add_argument("path"); ws.add_argument("--key"); ws.add_argument("--identity")
    ws.add_argument("--log"); ws.add_argument("--verify", action="store_true")
    ws.add_argument("--generate-key", metavar="PATH")
    ws.add_argument("--pq-key")
    ws.add_argument("--generate-pq-key", metavar="PATH")
    ws.set_defaults(fn=lambda a: witness_main(([a.path] + (["--key", a.key] if a.key else [])
                                              + (["--identity", a.identity] if a.identity else [])
                                              + (["--log", a.log] if a.log else [])
                                              + (["--verify"] if a.verify else [])
                                              + (["--generate-key", a.generate_key] if a.generate_key else [])
                                              + (["--pq-key", a.pq_key] if a.pq_key else [])
                                              + (["--generate-pq-key", a.generate_pq_key] if a.generate_pq_key else []))))

    c = sub.add_parser("chain", help="verify a list of receipts and their prev_receipt links")
    c.add_argument("path"); c.add_argument("--key")
    c.set_defaults(fn=_cmd_chain)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
