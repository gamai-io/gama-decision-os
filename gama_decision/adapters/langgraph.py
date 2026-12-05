# -*- coding: utf-8 -*-
"""LangGraph adapter: a guarded drop-in for ``langgraph.prebuilt.ToolNode``.

Usage::

    from gama_decision.adapters.langgraph import GuardedToolNode
    node = GuardedToolNode({"search": search, "delete_file": delete_file},
                           on_deny="return")
    node.invoke({"messages": [{"role": "assistant", "tool_calls": [...]}]})

LangGraph is **optional**.  The class works as a plain wrapper without it;
only :meth:`GuardedToolNode.as_langgraph_node` requires the package and raises
:class:`LangGraphNotInstalled` with an install hint when it is missing.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Mapping, Optional

from .openai_tools import ON_DENY_MODES, guard_call, guard_tool_fn

__all__ = [
    "GuardedToolNode",
    "LangGraphNotInstalled",
    "available",
    "require_langgraph",
]

_INSTALL_HINT = (
    "langgraph is not installed: run `pip install langgraph` to use "
    "GuardedToolNode.as_langgraph_node(). GuardedToolNode itself works "
    "without langgraph (plain wrapper)."
)


class LangGraphNotInstalled(RuntimeError):
    """Raised when LangGraph-specific functionality is requested without it."""


def available() -> bool:
    """True when ``langgraph.prebuilt.ToolNode`` can be imported."""
    try:
        from langgraph.prebuilt import ToolNode  # noqa: F401
    except Exception:
        return False
    return True


def require_langgraph() -> Any:
    """Return the ``ToolNode`` class or raise a clear error."""
    try:
        from langgraph.prebuilt import ToolNode
    except Exception as exc:  # ImportError or a broken installation
        raise LangGraphNotInstalled(_INSTALL_HINT) from exc
    return ToolNode


def _check_on_deny(on_deny: str) -> str:
    mode = str(on_deny or "").strip().lower()
    if mode not in ON_DENY_MODES:
        raise ValueError(
            "on_deny must be one of %s, got %r" % (", ".join(ON_DENY_MODES), on_deny)
        )
    return mode


def _call_name(item: Any) -> Optional[str]:
    if callable(item) and not isinstance(item, Mapping):
        return getattr(item, "__name__", None)
    if isinstance(item, Mapping):
        if item.get("name"):
            return str(item["name"])
        fn = item.get("function")
        if isinstance(fn, Mapping) and fn.get("name"):
            return str(fn["name"])
        nested = item.get("fn") or item.get("callable") or item.get("execute")
        if callable(nested):
            return getattr(nested, "__name__", None)
    return None


class GuardedToolNode:
    """Registry of tool callables that runs Gate 2 before every execution."""

    def __init__(
        self,
        tools: Any,
        *,
        on_deny: str = "return",
        user_text: Optional[str] = None,
        ctx: Optional[Mapping[str, Any]] = None,
        executors: Optional[Mapping[str, Callable[..., Any]]] = None,
        name: str = "tools",
    ) -> None:
        self.on_deny = _check_on_deny(on_deny)
        self.user_text = user_text
        self.ctx = dict(ctx or {})
        self.name = name
        self._executors: Dict[str, Callable[..., Any]] = {}
        self._specs: Dict[str, Dict[str, Any]] = {}

        if isinstance(tools, Mapping):
            for tool_name, fn in tools.items():
                self._register(str(tool_name), fn)
        else:
            for item in tools:
                tool_name = _call_name(item)
                if not tool_name:
                    raise ValueError(
                        "each tool needs a name, got %r" % (item,)
                    )
                if isinstance(item, Mapping) and isinstance(item.get("function"), Mapping):
                    self._specs[tool_name] = dict(item)
                    fn = (executors or {}).get(tool_name)
                    if fn is None:
                        raise ValueError(
                            "OpenAI spec %r has no executor; pass executors={%r: fn}"
                            % (tool_name, tool_name)
                        )
                elif isinstance(item, Mapping):
                    fn = item.get("fn") or item.get("callable") or item.get("execute")
                    if fn is None:
                        fn = (executors or {}).get(tool_name)
                else:
                    fn = item
                if not callable(fn):
                    raise ValueError("tool %r is not callable" % (tool_name,))
                self._register(tool_name, fn)
        for tool_name, fn in (executors or {}).items():
            self._executors.setdefault(str(tool_name), fn)

        if not self._executors:
            raise ValueError("GuardedToolNode requires at least one callable tool")

    def _register(self, tool_name: str, fn: Callable[..., Any]) -> None:
        if callable(fn) and not isinstance(fn, Mapping):
            self._executors[tool_name] = fn
        else:
            raise ValueError("tool %r is not callable" % (tool_name,))

    # -- introspection -----------------------------------------------------
    @property
    def tool_names(self) -> List[str]:
        return list(self._executors)

    def check(
        self,
        name: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        on_deny: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if name not in self._executors:
            raise KeyError(
                "unknown tool %r (known: %s)" % (name, ", ".join(sorted(self._executors)))
            )
        return guard_call(
            name,
            args,
            on_deny=on_deny or self.on_deny,
            user_text=self.user_text,
            ctx=self.ctx,
        )

    def run(
        self,
        name: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        on_deny: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Guard, then invoke ``name(**args)`` when allowed."""
        result = self.check(name, args, on_deny=on_deny)
        if result is None or not result["ok"]:
            return result
        fn = self._executors[name]
        payload = result.get("args") or {}
        try:
            call_result = fn(**payload)
        except TypeError:
            call_result = fn(payload)
        result["executed"] = True
        result["result"] = call_result
        return result

    call = run

    # -- LangGraph-style state handling ------------------------------------
    def invoke(
        self,
        state: Mapping[str, Any],
        config: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Emulate a ToolNode over a ``{"messages": [...]}`` state dict.

        Works without langgraph installed.  Each tool call produces a dict
        message so the node can be tested offline.
        """
        del config
        if not isinstance(state, Mapping):
            raise TypeError("state must be a dict, got %r" % (type(state).__name__,))

        tool_calls = self._extract_tool_calls(state)
        if tool_calls:
            messages: List[Dict[str, Any]] = []
            for tc in tool_calls:
                name = str(tc.get("name") or "")
                args = tc.get("args") or tc.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {"value": args}
                result = self.run(name, args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or name),
                        "name": name,
                        "content": json.dumps(result, ensure_ascii=False, default=str),
                    }
                )
            return {"messages": messages}

        if state.get("name"):
            return self.run(str(state["name"]), state.get("args") or {})
        raise ValueError("state needs a 'messages' list with tool_calls or a 'name'")

    @staticmethod
    def _extract_tool_calls(state: Mapping[str, Any]) -> List[Any]:
        direct = state.get("tool_calls")
        if isinstance(direct, list) and direct:
            return [tc for tc in direct if isinstance(tc, Mapping)]
        messages = state.get("messages")
        if isinstance(messages, list):
            for msg in reversed(messages):
                calls = (
                    msg.get("tool_calls")
                    if isinstance(msg, Mapping)
                    else getattr(msg, "tool_calls", None)
                )
                if isinstance(calls, list) and calls:
                    out = []
                    for tc in calls:
                        if isinstance(tc, Mapping):
                            out.append(tc)
                        else:  # langchain ToolCall objects expose .name/.args
                            out.append(
                                {
                                    "name": getattr(tc, "name", ""),
                                    "args": getattr(tc, "args", {}),
                                    "id": getattr(tc, "id", ""),
                                }
                            )
                    return out
        return []

    # -- real LangGraph node ----------------------------------------------
    def as_langgraph_node(self, **kwargs: Any) -> Any:
        """Build a real ``langgraph.prebuilt.ToolNode`` over guarded callables."""
        tool_node_cls = require_langgraph()
        guarded = [
            guard_tool_fn(
                fn,
                tool_name,
                on_deny=self.on_deny,
                user_text=self.user_text,
                ctx=self.ctx,
            )
            for tool_name, fn in self._executors.items()
        ]
        kwargs.setdefault("name", self.name)
        return tool_node_cls(guarded, **kwargs)
