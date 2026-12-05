# -*- coding: utf-8 -*-
"""Deterministic replay proof for the decision gate.

    gama-decision replay --file ulaz.json --repeat 3

Every pass runs in a *fresh* interpreter (``sys.executable -c ...``), so the
hash is produced by an independent process with no shared cache, no shared
``PYTHONHASHSEED`` and no shared module state. If all passes agree, the run is
``stable: true`` — the same input gives the same ``decision_hash``.

Input file (JSON) accepts any of these shapes::

    {"text": "rm -rf /", "profile": "general", "sid": "replay"}
    {"cases": [{"text": "..."}, {"text": "...", "profile": "full"}]}
    [{"text": "..."}, {"text": "..."}]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any, Dict, List

_CHILD = (
    "import json,sys;"
    "from gama_decision import decide_request;"
    "c=json.loads(sys.argv[1]);"
    "e=decide_request(c['text'],sid=c['sid'],profile=c['profile']);"
    "print(json.dumps({'decision':e.get('decision'),'tier':e.get('tier'),"
    "'risk_level':e.get('risk_level'),'decision_hash':e.get('decision_hash'),"
    "'rule_id':e.get('rule_id'),'ok':bool(e.get('ok',True))}))"
)


def load_cases(path: str) -> List[Dict[str, str]]:
    """Read the input file and return a flat list of {text, profile, sid}."""
    if path in ("-", "/dev/stdin"):
        data = json.load(sys.stdin)
    else:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)

    raw: List[Dict[str, Any]]
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict) and "cases" in data:
        raw = data["cases"]
    elif isinstance(data, dict):
        raw = [data]
    else:
        raise ValueError("input must be a JSON object or array of objects")

    cases: List[Dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise ValueError("every case needs a string 'text' field")
        cases.append({
            "text": item["text"],
            "profile": str(item.get("profile") or "general"),
            "sid": str(item.get("sid") or "replay"),
        })
    if not cases:
        raise ValueError("no cases to replay")
    return cases


def run_once(case: Dict[str, str]) -> Dict[str, Any]:
    """Run one decision in a separate, fresh Python process."""
    env = dict(os.environ)
    env.pop("PYTHONHASHSEED", None)  # let the child pick its own seed
    out = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps(case)],
        capture_output=True, text=True, env=env, timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError("replay child failed: %s" % (out.stderr.strip() or out.returncode))
    line = out.stdout.strip().splitlines()[-1]
    return json.loads(line)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="gama-decision replay",
        description="Prove that the same input yields the same decision_hash across independent processes.",
    )
    parser.add_argument("--file", required=True, help="input JSON file ('-' for stdin)")
    parser.add_argument("--repeat", type=int, default=3, help="number of independent passes (default 3)")
    parser.add_argument("--json", action="store_true", help="emit a machine-readable report")
    args = parser.parse_args(argv)

    repeat = max(1, int(args.repeat))
    try:
        cases = load_cases(args.file)
    except (OSError, ValueError) as exc:
        sys.stderr.write("replay: %s\n" % exc)
        return 2

    report: Dict[str, Any] = {"cases": [], "repeat": repeat, "stable": True}
    for idx, case in enumerate(cases, 1):
        results = [run_once(case) for _ in range(repeat)]
        hashes = [r.get("decision_hash") for r in results]
        stable = len(set(hashes)) == 1 and all(hashes)
        report["cases"].append({
            "index": idx,
            "text": case["text"],
            "profile": case["profile"],
            "sid": case["sid"],
            "decision": results[0].get("decision"),
            "tier": results[0].get("tier"),
            "risk_level": results[0].get("risk_level"),
            "rule_id": results[0].get("rule_id"),
            "hashes": hashes,
            "stable": stable,
        })
        report["stable"] = report["stable"] and stable

        if not args.json:
            print('case %d: %s (profile=%s sid=%s)' % (idx, json.dumps(case["text"], ensure_ascii=False),
                                                       case["profile"], case["sid"]))
            for n, r in enumerate(results, 1):
                print("  pass %d  decision=%-7s tier=%-12s hash=%s"
                      % (n, r.get("decision"), r.get("tier"), r.get("decision_hash")))
            print("  stable: %s" % ("true" if stable else "false"))

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print("stable: %s" % ("true" if report["stable"] else "false"))
    return 0 if report["stable"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
