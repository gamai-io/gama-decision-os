"""`gama-decision log` — verify and inspect the append-only decision log."""
from __future__ import annotations

import argparse
import json
import sys

from .decision_log import read_entries, verify_log


def _cmd_verify(args) -> int:
    out = verify_log(args.path)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


def _cmd_tail(args) -> int:
    entries = read_entries(args.path)
    for e in entries[-args.n:]:
        print(json.dumps(e, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gama-decision log")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("verify", help="check the hash chain of a JSONL decision log")
    v.add_argument("path")
    v.set_defaults(fn=_cmd_verify)

    t = sub.add_parser("tail", help="print the last N entries")
    t.add_argument("path")
    t.add_argument("-n", type=int, default=10)
    t.set_defaults(fn=_cmd_tail)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
