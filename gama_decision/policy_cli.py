"""`gama-decision policy` — validate and evaluate a policy file.

Kept separate from policy.py so the engine stays import-only and the CLI stays
thin. Both commands print JSON and use exit codes an auditor can script on.
"""
from __future__ import annotations

import argparse
import json
import sys

from .policy import PolicyError, diff_policies, load_policy
from .policy_sign import sign_policy, verify_policy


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


def _cmd_diff(args) -> int:
    """Two policies in, the rule changes and the verdict flips out; exit 2 when something loosened."""
    try:
        old = load_policy(args.old)
        new = load_policy(args.new)
    except PolicyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    probes = None
    if args.probes:
        try:
            raw = json.loads(open(args.probes, encoding="utf-8").read())
            probes = [(item["tool"], item.get("args") or {}) for item in raw.get("probes") or raw]
        except Exception as exc:  # noqa: BLE001 - a bad probe file is the caller's problem, reported as JSON
            print(json.dumps({"ok": False, "error": "probe file: %s" % exc}, ensure_ascii=False))
            return 1
    report = diff_policies(old, new, probes=probes)
    report["ok"] = True
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 2 if report["loosening"] else 0
    print("policy %s -> %s" % (str(report["old_hash"])[:12], str(report["new_hash"])[:12]))
    print("rules: +%d -%d ~%d   probes: %d" % (len(report["added_rules"]), len(report["removed_rules"]),
                                               len(report["changed_rules"]), report["probes"]))
    for rule_id in report["removed_rules"]:
        print("  removed rule  %s" % rule_id)
    for rule_id in report["added_rules"]:
        print("  added rule    %s" % rule_id)
    for rule_id in report["changed_rules"]:
        print("  changed rule  %s" % rule_id)
    for flip in report["flips"]:
        tag = "LOOSENED" if flip in report["loosened"] else "tightened"
        print("  %-10s %s %s: %s -> %s" % (tag, flip["tool"], json.dumps(flip["args"], ensure_ascii=False),
                                           flip["before"], flip["after"]))
    if report["loosening"]:
        print("\n%d call(s) became easier to run; a reviewer must approve this change." % len(report["loosened"]))
        return 2
    print("\nno probe became easier to run" + ("" if not report["flips"] else "; %d tightened" % len(report["tightened"])))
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


def _cmd_sign(args) -> int:
    try:
        out = sign_policy(args.file, args.key, args.out)
    except PolicyError as exc:
        print(json.dumps({"ok": False, "err": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, "policy_hash": out["policy_hash"],
                      "policy_revision": out["policy_hash"][:12],
                      "key_id": out["key_id"], "sig": args.out or args.file + ".sig"}, ensure_ascii=False))
    return 0


def _cmd_verify(args) -> int:
    out = verify_policy(args.file, args.sig)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gama-decision policy")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="parse a policy file and report problems")
    v.add_argument("file")
    v.set_defaults(fn=_cmd_validate)

    sg = sub.add_parser("sign", help="sign a policy file with an Ed25519 key")
    sg.add_argument("file"); sg.add_argument("--key", required=True); sg.add_argument("--out")
    sg.set_defaults(fn=_cmd_sign)

    vf = sub.add_parser("verify", help="verify a policy signature sidecar")
    vf.add_argument("file"); vf.add_argument("--sig")
    vf.set_defaults(fn=_cmd_verify)

    e = sub.add_parser("eval", help="evaluate one tool call against a policy file")
    e.add_argument("file")
    e.add_argument("--tool", required=True)
    e.add_argument("--args", default="{}", help="JSON object with the call arguments")
    e.set_defaults(fn=_cmd_eval)

    df = sub.add_parser("diff", help="compare two policy files; exit 2 when a call became easier to run")
    df.add_argument("old"); df.add_argument("new")
    df.add_argument("--probes", help='JSON {"probes": [{"tool": ..., "args": {...}}]} (defaults to a built-in set)')
    df.add_argument("--json", action="store_true")
    df.set_defaults(fn=_cmd_diff)

    h = sub.add_parser("hash", help="print the canonical content hash of a policy")
    h.add_argument("file")
    h.set_defaults(fn=_cmd_hash)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
