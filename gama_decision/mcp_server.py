"""Minimal MCP (Model Context Protocol) server for gama-decision-os.

Speaks JSON-RPC 2.0 over stdio, so any MCP client (Claude Desktop, Cursor,
OpenCode, Glama) can call the deterministic decision gate without an SDK.

Tools:
  gama_decide       — run the L0 pre-routing gate on a user request
  gama_decide_tool  — check one concrete tool call against the gate
  gama_metrics      — counters and cache statistics

Protocol: https://modelcontextprotocol.io/specification (2025-06-18 core,
stdio transport). No third-party dependencies.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict

import os

from . import __version__ as _PKG_VERSION
from .decision_l0 import decide_request, decide_tool, status as metrics

SERVER_NAME = "gama-decision-os"
PROTOCOL = "2025-06-18"

# Versioned MCP contract shipped with the package (gama_decision/mcp_contract.json) is the single
# source of truth; the constants below are read from it so a version bump cannot leave them behind.
_CONTRACT_PATH = os.path.join(os.path.dirname(__file__), "mcp_contract.json")
try:
    with open(_CONTRACT_PATH, "r", encoding="utf-8") as _fh:
        _CONTRACT_META = json.load(_fh)
except Exception:  # pragma: no cover - packaging without the data file
    _CONTRACT_META = {}
SERVER_VERSION = _PKG_VERSION
CONTRACT_VERSION = str(_CONTRACT_META.get("contractVersion") or _PKG_VERSION)
SCHEMA_VERSION = str(_CONTRACT_META.get("schemaVersion") or "1.0.0")

TOOLS = [
    {
        "name": "gama_decide",
        "description": (
            "Decide before acting: returns the deterministic L0 verdict for a request "
            "(allow / sandbox / ask / deny), its risk tier, a decision hash and the "
            "evidence the answer must carry. Under 5 ms, no LLM call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "the user request or agent goal"},
                "profile": {"type": "string", "description": "policy profile", "default": "general"},
                "sid": {"type": "string", "description": "session id for cache scoping", "default": "default"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "gama_decide_tool",
        "description": (
            "Check one concrete tool call (shell command, SQL, file write, HTTP call) "
            "against the gate. Returns allow / sandbox / ask / deny with the reason and "
            "the parent decision hash."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "description": "tool name, e.g. shell, sql, write"},
                "args": {"type": "object", "description": "the arguments that will be executed"},
                "user_text": {"type": "string", "description": "the request that authorised the call"},
            },
            "required": ["tool"],
        },
    },
    {
        "name": "gama_metrics",
        "description": "Counters for the decision gate: calls, cache hits, escalations, latency.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def contract() -> Dict[str, Any]:
    """Return the packaged, versioned MCP contract (single source of truth)."""
    import os

    path = os.path.join(os.path.dirname(__file__), "mcp_contract.json")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _envelope_summary(env: Dict[str, Any]) -> Dict[str, Any]:
    keep = (
        "decision", "tier", "risk", "risk_level", "confidence", "decision_hash",
        "rule_id", "latency_ms", "intent", "domain", "complexity", "model_pick",
        "expected_evidence_spec", "abstained", "cached", "engine_hint",
    )
    return {k: env.get(k) for k in keep if k in env}


def call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "gama_decide":
        env = decide_request(
            str(args.get("text") or ""),
            sid=str(args.get("sid") or "default"),
            profile=str(args.get("profile") or "general"),
        )
        out = _envelope_summary(env)
        out["ok"] = bool(env.get("ok", True))
        return out
    if name == "gama_decide_tool":
        res = decide_tool(
            str(args.get("tool") or ""),
            args.get("args") if isinstance(args.get("args"), dict) else {},
            {"user_text": str(args.get("user_text") or "")},
        )
        return res
    if name == "gama_metrics":
        return {"ok": True, "metrics": metrics()}
    raise ValueError("unknown tool: %s" % name)


def _reply(msg_id: Any, result: Any) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
    sys.stdout.flush()


def _error(msg_id: Any, code: int, message: str) -> None:
    sys.stdout.write(json.dumps(
        {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}) + "\n")
    sys.stdout.flush()


def handle(msg: Dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        _reply(msg_id, {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": SERVER_NAME,
                "version": SERVER_VERSION,
                "contractVersion": CONTRACT_VERSION,
                "schemaVersion": SCHEMA_VERSION,
            },
        })
        return
    if method == "gama/contract":
        _reply(msg_id, {
            "contractVersion": CONTRACT_VERSION,
            "schemaVersion": SCHEMA_VERSION,
            "tools": [t["name"] for t in TOOLS],
        })
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        _reply(msg_id, {})
        return
    if method == "tools/list":
        _reply(msg_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            result = call_tool(str(name), args if isinstance(args, dict) else {})
            _reply(msg_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                            "isError": False})
        except Exception as exc:  # noqa: BLE001 - surface the error to the client
            _reply(msg_id, {"content": [{"type": "text", "text": "error: %s" % exc}],
                            "isError": True})
        return
    if msg_id is not None:
        _error(msg_id, -32601, "method not found: %s" % method)


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if isinstance(msg, list):
            for m in msg:
                handle(m)
        else:
            handle(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
