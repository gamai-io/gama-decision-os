#!/usr/bin/env python3
"""Ask two independent witnesses to countersign one receipt, then require both.

A witness is a host with its own key that signs a receipt hash and logs it. One witness proves the hash
existed at a time and that nobody rewrote the receipt since. Two witnesses on two hosts prove it even if one
host is lost, compromised, or simply wrong — and the client is what decides how many is enough.

    python3 examples/dual_witness.py --hash <sha256> \
        --witness https://gamai.io/witness \
        --witness http://100.96.186.2:8801/witness

    python3 examples/dual_witness.py --envelope receipt.json --min 2 --json out.json

Exit code 0 only when every witness answered and the signatures verify at the requested count.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:                       # runnable from a checkout and from the installed package
    sys.path.insert(0, str(ROOT))

from gama_decision.witness import (envelope_hash, verify_witnesses,  # noqa: E402
                                   verify_witnesses_for_digest)


def post(url: str, payload: dict, timeout: float = 10.0) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "content-type": "application/json",
        # a bare urllib UA is refused by the CDN in front of gamai.io; this identifies the client instead
        "user-agent": "gama-decision-os-dual-witness/1 (+https://gamai.io)",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def collect(envelope: dict, urls, post=post) -> dict:
    """Add each witness's countersignature to the envelope; failures are recorded, never guessed around."""
    answers, failures = [], []
    for url in urls:
        try:
            reply = post(url, {"receipt_hash": envelope["receipt_hash"]})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            failures.append({"url": url, "error": str(exc)})
            continue
        if not reply.get("ok") or not isinstance(reply.get("witness"), dict):
            failures.append({"url": url, "error": reply.get("err") or "no witness in reply"})
            continue
        witness = dict(reply["witness"])
        witness["witness_url"] = url
        envelope.setdefault("witnesses", []).append(witness)
        answers.append({"url": url, "identity": witness.get("identity"), "key_id": witness.get("key_id"),
                        "alg": witness.get("alg"), "at": witness.get("at")})
    return {"answers": answers, "failures": failures}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hash", help="receipt hash to witness (64 hex characters)")
    parser.add_argument("--envelope", help="an existing gamai.receipt/1 JSON envelope")
    parser.add_argument("--witness", action="append", default=[], help="witness URL (repeat for each)")
    parser.add_argument("--min", type=int, default=None, help="how many distinct witnesses are required")
    parser.add_argument("--json", help="write the signed envelope and the report here")
    args = parser.parse_args(argv)

    if args.envelope:
        envelope = json.loads(Path(args.envelope).read_text(encoding="utf-8"))
        if envelope.get("schema") != "gamai.receipt/1":
            print("not a gamai.receipt/1 envelope")
            return 2
        envelope.setdefault("receipt_hash", envelope_hash(envelope))
    elif args.hash:
        envelope = {"schema": "gamai.receipt/1", "subject": {}, "hashes": {}, "issuer": {},
                    "receipt_hash": args.hash}
    else:
        parser.error("--hash or --envelope is required")

    urls = args.witness or ["https://gamai.io/witness"]
    required = args.min if args.min is not None else len(urls)
    report = collect(envelope, urls)
    if args.hash and not args.envelope:
        # a bare hash has no envelope to recompute; the witnesses signed the digest itself
        verified = verify_witnesses_for_digest(envelope["receipt_hash"], envelope.get("witnesses") or [],
                                              min_witnesses=required)
    else:
        verified = verify_witnesses(envelope, min_witnesses=required)

    print("receipt %s" % envelope["receipt_hash"][:16])
    for answer in report["answers"]:
        print("  ok     %-42s %-22s %-18s %s" % (answer["url"][:42], answer["identity"],
                                                 answer["key_id"], answer["at"]))
    for failure in report["failures"]:
        print("  FAILED %-42s %s" % (failure["url"][:42], failure["error"]))
    print("\n%d witness(es) collected, %d required, signatures %s"
          % (len(report["answers"]), required, "verify" if verified else "DO NOT verify"))

    if args.json:
        Path(args.json).write_text(json.dumps({"envelope": envelope, "report": report,
                                               "required": required, "verified": verified},
                                              indent=1, ensure_ascii=False), encoding="utf-8")
        print("written to %s" % args.json)
    return 0 if verified and not report["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
