"""`gama-decision sufficiency` — answer/clarify/abstain for a given probability."""
from __future__ import annotations

import argparse
import json
import sys

from .sufficiency import AnswerGate


def _cmd_check(args) -> int:
    gate = AnswerGate(judge=lambda text: {"p": args.p, "model": args.model},
                      answer_at=args.answer_at, abstain_below=args.abstain_below,
                      min_passages=args.min_passages)
    out = gate.check(args.question, args.candidate or [])
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["action"] == "answer" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gama-decision sufficiency")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="decide answer / clarify / abstain")
    c.add_argument("--question", required=True)
    c.add_argument("--candidate", action="append", default=[])
    c.add_argument("--p", type=float, required=True, help="the judge's calibrated probability")
    c.add_argument("--model", default="external")
    c.add_argument("--answer-at", type=float, default=0.80)
    c.add_argument("--abstain-below", type=float, default=0.40)
    c.add_argument("--min-passages", type=int, default=1)
    c.set_defaults(fn=_cmd_check)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
