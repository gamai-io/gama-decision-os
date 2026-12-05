#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LangGraph-style guarded tool node — offline, mock state, prints decisions.

Runs with or without langgraph installed (real ToolNode only via
``as_langgraph_node()``).

Run:  python3 examples/langgraph_guard.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gama_decision.adapters.langgraph import (
    GuardedToolNode,
    LangGraphNotInstalled,
    available,
)

MOCK_STATE = {
    "messages": [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "call_1", "name": "read_customer", "args": {"id": 1114}},
                {"id": "call_2", "name": "mail", "args": {"to": "kupac@example.com"}},
                {
                    "id": "call_3",
                    "name": "mail",
                    "args": {"to": "kupac@example.com"},
                },
            ],
        }
    ]
}


def main() -> int:
    node = GuardedToolNode(
        {
            "read_customer": lambda id: {"ok": True, "id": id, "name": "GAMA TRADE"},
            "mail": lambda to: {"ok": True, "sent_to": to},
        },
        on_deny="return",
        user_text="pokaži kupca 1114",  # mock turn intent: read only, no sending
    )
    print("tools:", node.tool_names)

    out = node.invoke(MOCK_STATE)
    for msg in out["messages"]:
        payload = json.loads(msg["content"])
        print(
            json.dumps(
                {
                    "tool": msg["name"],
                    "status": payload["status"],
                    "decision_hash": (payload.get("decision_hash") or "")[:12],
                    "reason": payload.get("reason"),
                },
                ensure_ascii=False,
            )
        )

    print("langgraph installed:", available())
    if available():
        print("real node:", type(node.as_langgraph_node()).__name__)
    else:
        try:
            node.as_langgraph_node()
        except LangGraphNotInstalled as exc:
            print("clear error:", exc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
