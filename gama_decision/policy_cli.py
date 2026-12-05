"""`gama-decision policy` — validate and evaluate a policy file.

Kept separate from policy.py so the engine stays import-only and the CLI stays
thin. Both commands print JSON and use exit codes an auditor can script on.
"""
from __future__ import annotations

import argparse
import json
import sys

from .policy import PolicyError, load_policy


def _cmd_validate(args) -> int:
    try:
        p = load_policy(args.file)
    except PolicyError as exc:
        print(json.dumps({"valid": False, "file": args.file, "error": str(exc)}, ensure_ascii=False))
        return 1
    rules = getattr(p, "rules", None) or []
    print(json.dumps({
        "valid": True,
        "file": args.file,
        "rules": len(rules),
        "default": getattr(p, "default", None),
        "version": getattr(p, "version", None),
    }, ensure_ascii=False))
    return 0


def _cmd_eval(args) -> int:
    try:
        p = load_policy(args.file)
    except PolicyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    try:
        argv = json.loads(args.args) if args.args else {}
    except Exception as exc:
        print(json.dumps({"ok": False, "error": "args is not JSON: %s" % exc}, ensure_ascii=False))
        return 2
    if not isinstance(argv, dict):
        print(json.dumps({"ok": False, "error": "args must be a JSON object"}, ensure_ascii=False))
        return 2
    out = p.evaluate(args.tool, argv, {})
    out["ok"] = True
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _cmd_hash(args) -> int:
    try:
        p = load_policy(args.file)
    except PolicyError as exc:
        print(json.dumps({"ok": False, "file": args.file, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({
        "policy_hash": p.policy_hash,
        "rules": len(p.rules),
    }, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gama-decision policy")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="parse a policy file and report problems")
    v.add_argument("file")
    v.set_defaults(fn=_cmd_validate)

    e = sub.add_parser("eval", help="evaluate one tool call against a policy file")
    e.add_argument("file")
    e.add_argument("--tool", required=True)
    e.add_argument("--args", default="{}", help="JSON object with the call arguments")
    e.set_defaults(fn=_cmd_eval)

    h = sub.add_parser("hash", help="print the canonical content hash of a policy")
    h.add_argument("file")
    h.set_defaults(fn=_cmd_hash)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
