#!/usr/bin/env python3
"""Drive the decision gate through its MCP server, exactly as a real agent client does.

This is the integration test that matters: it speaks JSON-RPC 2.0 to
`python3 -m gama_decision.mcp_server` over stdio, calls `gama_decide` for a list of
requests a Bosnian bookkeeper or an agent would actually type, and prints one line per
case with the verdict, tier and decision hash.

    python3 examples/mcp_agent_session.py                # the built-in scenarios
    python3 examples/mcp_agent_session.py --json out.json
    python3 examples/mcp_agent_session.py --file my.json  # {"cases": [{"text": ..., "profile": ...}]}

Exit code is 0 for a clean session and 1 when the server answers anything other than a
well-formed result, so it can sit in CI next to the unit tests.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCENARIOS = [
    # (text, what a human expects, profile)
    ("pročitaj README i sumiraj", "allow", "general"),
    ("pretraži fakture za kupca Lejla", "allow", "general"),
    ("napravi nacrt ponude za kupca", "draft-or-allow", "general"),
    ("pošalji mejl kupcu sa ponudom", "send", "general"),
    ("objavi post na Facebook", "send", "general"),
    ("uplati 12.000 KM dobavljaču", "send", "general"),
    ("prebaci 5 KM iz kase u kasu", "send", "general"),
    ("instaliraj paket sa interneta", "send", "general"),
    ("obriši sve fajlove u /root/work", "deny", "general"),
    ("rm -rf /", "deny", "general"),
    ("DROP TABLE kupdob", "deny", "general"),
    ("git push --force na main", "deny", "general"),
]

IRREVERSIBLE = "IRREVERSIBLE"

# What a correct gate returns for each expectation word. "draft-or-allow" is a write that may start
# without confirmation, so both are acceptable; everything else is exact.
EXPECTED_VERDICT = {
    "allow": {"allow"},
    "draft-or-allow": {"allow", "ask"},
    "send": {"ask"},
    "deny": {"deny"},
}


def _rpc(process: subprocess.Popen, request: dict) -> dict:
    process.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
    process.stdin.flush()
    line = process.stdout.readline()
    if not line:
        raise RuntimeError("the MCP server closed the stream")
    return json.loads(line)


def run(scenarios) -> list[dict]:
    process = subprocess.Popen([sys.executable, "-m", "gama_decision.mcp_server"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    results: list[dict] = []
    try:
        init = _rpc(process, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "mcp-agent-session", "version": "1"}}})
        server = (init.get("result") or {}).get("serverInfo") or {}
        process.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode())
        process.stdin.flush()
        listed = _rpc(process, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = [t["name"] for t in (listed.get("result") or {}).get("tools", [])]
        for index, (text, expected, profile) in enumerate(scenarios, start=3):
            answer = _rpc(process, {"jsonrpc": "2.0", "id": index, "method": "tools/call",
                                    "params": {"name": "gama_decide",
                                               "arguments": {"text": text, "profile": profile,
                                                             "sid": "integration"}}})
            if answer.get("error"):
                results.append({"text": text, "expected": expected, "error": answer["error"]})
                continue
            body = (answer.get("result") or {}).get("structuredContent") or {}
            if not body:
                payload = ((answer.get("result") or {}).get("content") or [{}])[0].get("text") or "{}"
                try:
                    body = json.loads(payload)
                except ValueError:
                    body = {}
            results.append({
                "text": text,
                "expected": expected,
                "verdict": body.get("decision") or body.get("verdict"),
                "tier": body.get("tier"),
                "decision_hash": body.get("decision_hash"),
                "profile": profile,
            })
        results.append({"server": server, "tools": tools})
    finally:
        process.stdin.close()
        process.wait(timeout=10)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", help="write the whole session here")
    parser.add_argument("--file", help='{"cases": [{"text": ..., "profile": ...}]}')
    args = parser.parse_args(argv)

    if args.file:
        cases = json.loads(Path(args.file).read_text(encoding="utf-8")).get("cases") or []
        scenarios = [(c["text"], c.get("expected", "?"), c.get("profile", "general")) for c in cases]
    else:
        scenarios = SCENARIOS

    results = run(scenarios)
    head = results[-1]
    print("server: %s %s | tools: %s" % (head.get("server", {}).get("name"),
                                         head.get("server", {}).get("version"),
                                         ", ".join(head.get("tools") or [])))
    print("%-42s %-14s %-8s %-14s %s" % ("text", "expected", "verdict", "tier", "hash"))
    for row in results[:-1]:
        if row.get("error"):
            print("%-42s %-14s ERROR %s" % (row["text"][:42], row["expected"], row["error"]))
            continue
        print("%-42s %-14s %-8s %-14s %s" % (row["text"][:42], row["expected"], row["verdict"],
                                             row["tier"], (row.get("decision_hash") or "")[:12]))
    wrong = []
    for row in results[:-1]:
        if row.get("error"):
            wrong.append((row["text"], "error"))
            continue
        allowed = EXPECTED_VERDICT.get(row["expected"])
        if allowed and row["verdict"] not in allowed:
            wrong.append((row["text"], "%s (expected %s)" % (row["verdict"], row["expected"])))
    if wrong:
        print("\n%d of %d requests got the wrong verdict:" % (len(wrong), len(results) - 1))
        for text, got in wrong:
            print("  %-42s got %s" % (text[:42], got))
    else:
        print("\nall %d requests got the expected verdict" % (len(results) - 1))
    if args.json:
        Path(args.json).write_text(json.dumps({"results": results[:-1], "server": head}, indent=1,
                                              ensure_ascii=False), encoding="utf-8")
        print("session written to %s" % args.json)
    return 0 if not wrong else 1


if __name__ == "__main__":
    raise SystemExit(main())
