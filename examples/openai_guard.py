#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI function-calling guard — offline, mock model, prints decisions.

Run:  python3 examples/openai_guard.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gama_decision.adapters.openai_tools import ToolDenied, guard_tools

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_customer",
            "description": "read one customer record",
            "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mail",
            "description": "send an e-mail",
            "parameters": {"type": "object", "properties": {"to": {"type": "string"}}},
        },
    },
]

# Local mock "model": it only proposes calls; nothing leaves the machine.
MOCK_TOOL_CALLS = [
    {"name": "read_customer", "args": {"id": 1114}, "user_text": "pokaži kupca 1114"},
    {"name": "mail", "args": {"to": "kupac@example.com"}, "user_text": "pokaži kupca 1114"},
    {"name": "mail", "args": {"to": "kupac@example.com"}, "user_text": "pošalji ponudu kupcu"},
]


def main() -> int:
    safe_tools = guard_tools(
        TOOLS,
        on_deny="raise",
        executors={
            "read_customer": lambda id: {"ok": True, "id": id, "name": "GAMA TRADE"},
            "mail": lambda to: {"ok": True, "sent_to": to},
        },
    )
    print("guarded tools:", safe_tools.tool_names)

    for call in MOCK_TOOL_CALLS:
        try:
            out = safe_tools.call(
                call["name"], call["args"], user_text=call["user_text"]
            )
            print(
                json.dumps(
                    {
                        "tool": call["name"],
                        "user_text": call["user_text"],
                        "status": out["status"],
                        "decision_hash": out["decision_hash"][:12],
                        "executed": out.get("executed"),
                        "result": out.get("result"),
                    },
                    ensure_ascii=False,
                )
            )
        except ToolDenied as exc:
            print(
                json.dumps(
                    {
                        "tool": call["name"],
                        "user_text": call["user_text"],
                        "status": "denied",
                        "reason": exc.reason,
                        "decision_hash": exc.decision_hash[:12],
                    },
                    ensure_ascii=False,
                )
            )

    # "return" mode keeps the loop alive with a structured refusal.
    soft = guard_tools(TOOLS, on_deny="return")
    print(
        "return mode:",
        json.dumps(soft.call("mail", {"to": "x@y.z"}), ensure_ascii=False),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
