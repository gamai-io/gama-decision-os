#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Testovi za adapters: OpenAI function-calling + LangGraph (stdlib only)."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gama_decision.adapters import openai_tools
from gama_decision.adapters.openai_tools import (
    ToolDenied,
    guard_call,
    guard_tool_fn,
    guard_tools,
)
from gama_decision.adapters.langgraph import (
    GuardedToolNode,
    LangGraphNotInstalled,
    available as langgraph_available,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "write a file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mail",
            "description": "send mail",
            "parameters": {"type": "object", "properties": {"to": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "run shell",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
        },
    },
]


def executors():
    return {
        "write_file": lambda path: {"ok": True, "path": path},
        "mail": lambda to: {"ok": True, "to": to},
        "bash": lambda command: {"ok": True, "rc": 0, "command": command},
    }


class AllowTest(unittest.TestCase):
    def test_allow_passes_and_executes(self):
        gt = guard_tools(TOOLS, on_deny="raise", executors=executors())
        r = gt.call("write_file", {"path": "/tmp/x"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "allowed")
        self.assertTrue(r["executed"])
        self.assertTrue(r["result"]["ok"])
        self.assertEqual(r["decision"], "allow")
        self.assertEqual(r["tier"], "DRAFT")

    def test_unknown_tool_gate_fails_open_as_read(self):
        r = guard_call("some_new_tool", {"q": 1})
        self.assertTrue(r["ok"])
        self.assertEqual(r["tier"], "READ")
        self.assertEqual(len(r["decision_hash"]), 64)

    def test_unknown_tool_in_tool_list_is_keyerror(self):
        gt = guard_tools(TOOLS)
        with self.assertRaises(KeyError):
            gt.check("nope", {})

    def test_disabled_gate_bypasses(self):
        with mock.patch.dict(os.environ, {"GAMA_DECISION_L0": "0"}):
            r = guard_call("mail", {"to": "a@b.c"})
        self.assertTrue(r["ok"])
        self.assertTrue(r.get("bypass"))
        self.assertEqual(r["decision_hash"], "")


class DenyTest(unittest.TestCase):
    def test_deny_raises_permission_error_with_hash_and_reason(self):
        with self.assertRaises(ToolDenied) as ctx:
            guard_call("mail", {"to": "a@b.c"})
        err = ctx.exception
        self.assertIsInstance(err, PermissionError)
        self.assertIn(err.decision_hash, str(err))
        self.assertIn("mail", str(err))
        self.assertEqual(len(err.decision_hash), 64)
        self.assertTrue(err.reason)

    def test_deny_return_mode_structured(self):
        r = guard_call("mail", {"to": "a@b.c"}, on_deny="return")
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "denied")
        self.assertEqual(r["decision"], "deny")
        self.assertEqual(len(r["decision_hash"]), 64)
        self.assertIn("mail", r["reason"])

    def test_deny_skip_mode_returns_none(self):
        r = guard_call("mail", {"to": "a@b.c"}, on_deny="skip")
        self.assertIsNone(r)

    def test_deny_skips_executor(self):
        calls = []
        gt = guard_tools(
            TOOLS,
            on_deny="return",
            executors={"mail": lambda to: calls.append(to) or {"ok": True}},
        )
        r = gt.call("mail", {"to": "a@b.c"}, user_text="kakvo je vrijeme")
        self.assertFalse(r["ok"])
        self.assertEqual(calls, [])

    def test_destructive_shell_blocked(self):
        with self.assertRaises(ToolDenied):
            guard_call("bash", {"command": "rm -rf /"})

    def test_invalid_on_deny_rejected(self):
        with self.assertRaises(ValueError):
            guard_call("write_file", {"path": "/tmp/a"}, on_deny="explode")
        with self.assertRaises(ValueError):
            guard_tools(TOOLS, on_deny="explode")

    def test_guard_tool_fn_deny(self):
        @guard_tool_fn
        def bash(command):
            return {"ok": True}

        with self.assertRaises(ToolDenied):
            bash("rm -rf /")


class AskTest(unittest.TestCase):
    def test_ask_returns_needs_approval(self):
        fake = {
            "ok": True,
            "decision": "ask",
            "decision_hash": "b" * 64,
            "reason": "ambiguous intent",
            "tier": "DRAFT",
            "risk": 0.5,
        }
        with mock.patch.object(openai_tools, "decide_tool", return_value=fake):
            r = guard_call("write_file", {"path": "/tmp/a"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "needs_approval")
        self.assertEqual(r["decision"], "ask")
        self.assertEqual(r["decision_hash"], "b" * 64)

    def test_sandbox_verdict_still_allow(self):
        fake = {
            "ok": True,
            "decision": "sandbox",
            "decision_hash": "c" * 64,
            "reason": "sandboxed",
            "tier": "DRAFT",
            "risk": 0.4,
        }
        with mock.patch.object(openai_tools, "decide_tool", return_value=fake):
            r = guard_call("write_file", {"path": "/tmp/a"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "allowed")


class ImmutabilityTest(unittest.TestCase):
    def test_args_not_mutated_and_returned_unchanged(self):
        args = {"path": "/tmp/x", "nested": {"a": [1, 2]}}
        snapshot = json.dumps(args, sort_keys=True)
        gt = guard_tools(TOOLS, executors=executors())
        r = gt.call("write_file", args)
        self.assertEqual(json.dumps(args, sort_keys=True), snapshot)
        self.assertEqual(r["args"], args)
        self.assertIsNot(r["args"], args)

    def test_guard_tools_does_not_mutate_original(self):
        snapshot = json.dumps(TOOLS, sort_keys=True)
        gt = guard_tools(TOOLS, annotate=True)
        self.assertEqual(json.dumps(TOOLS, sort_keys=True), snapshot)
        self.assertNotIn("x-gama-guard", TOOLS[0])
        self.assertIn("x-gama-guard", gt[0])
        self.assertIsInstance(gt, list)

    def test_default_specs_stay_openai_compatible(self):
        gt = guard_tools(TOOLS)
        self.assertEqual(json.dumps(gt), json.dumps(TOOLS))
        json.dumps(gt)  # must stay JSON-serializable

    def test_duplicate_and_invalid_specs_rejected(self):
        with self.assertRaises(ValueError):
            guard_tools([TOOLS[0], TOOLS[0]])
        with self.assertRaises(TypeError):
            guard_tools(["not-a-dict"])


class ChainedTest(unittest.TestCase):
    def test_two_calls_in_sequence(self):
        gt = guard_tools(TOOLS, on_deny="return", executors=executors())
        first = gt.call("write_file", {"path": "/tmp/a"})
        second = gt.call("mail", {"to": "a@b.c"})
        third = gt.call("write_file", {"path": "/tmp/b"})
        self.assertTrue(first["ok"])
        self.assertEqual(second["status"], "denied")
        self.assertTrue(third["ok"])
        self.assertNotEqual(first["decision_hash"], third["decision_hash"])

    def test_same_call_twice_is_stable(self):
        a = guard_call("write_file", {"path": "/tmp/a"})
        b = guard_call("write_file", {"path": "/tmp/a"})
        self.assertEqual(a["decision_hash"], b["decision_hash"])
        self.assertEqual(a["decision"], b["decision"])


class GuardedToolNodeTest(unittest.TestCase):
    def test_node_works_without_langgraph(self):
        node = GuardedToolNode(executors(), on_deny="return")
        self.assertEqual(sorted(node.tool_names), ["bash", "mail", "write_file"])
        r = node.run("write_file", {"path": "/tmp/a"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["executed"])
        self.assertEqual(r["result"]["path"], "/tmp/a")

    def test_node_denies(self):
        node = GuardedToolNode(executors(), on_deny="return")
        r = node.run("mail", {"to": "a@b.c"})
        self.assertEqual(r["status"], "denied")
        self.assertEqual(len(r["decision_hash"]), 64)

    def test_node_invoke_state(self):
        node = GuardedToolNode(executors(), on_deny="return")
        state = {
            "messages": [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "1", "name": "write_file", "args": {"path": "/tmp/a"}},
                        {"id": "2", "name": "mail", "args": {"to": "a@b.c"}},
                    ],
                }
            ]
        }
        out = node.invoke(state)
        self.assertEqual(len(out["messages"]), 2)
        self.assertEqual(out["messages"][0]["tool_call_id"], "1")
        self.assertIn('"allowed"', out["messages"][0]["content"])
        self.assertIn('"denied"', out["messages"][1]["content"])

    def test_missing_langgraph_clear_error(self):
        node = GuardedToolNode({"write_file": lambda path: path}, on_deny="return")
        if langgraph_available():
            self.assertIsNotNone(node.as_langgraph_node())
        else:
            with self.assertRaises(LangGraphNotInstalled) as ctx:
                node.as_langgraph_node()
            self.assertIn("pip install langgraph", str(ctx.exception))


class PerformanceTest(unittest.TestCase):
    def test_1000_guarded_calls_under_200ms(self):
        gt = guard_tools(TOOLS, executors=executors())
        # best of 3: a shared runner can stall one batch on a scheduler hiccup, a real slowdown
        # shows up in every batch
        best_ms = None
        for _ in range(3):
            t0 = time.perf_counter()
            for _ in range(1000):
                r = gt.call("write_file", {"path": "/tmp/a"}, user_text="napiši fajl")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            best_ms = elapsed_ms if best_ms is None else min(best_ms, elapsed_ms)
        self.assertTrue(r["ok"])
        self.assertLess(best_ms, 200.0, "1000 guarded calls took %.1f ms (best of 3)" % best_ms)


if __name__ == "__main__":
    unittest.main()
