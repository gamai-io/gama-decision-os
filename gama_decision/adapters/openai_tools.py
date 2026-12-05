# -*- coding: utf-8 -*-
"""OpenAI function-calling adapter for the GAMA Decision OS tool gate.

One line protects every tool schema::

    from gama_decision.adapters.openai_tools import guard_tools
    safe_tools = guard_tools(tools, on_deny="raise")

``guard_tools`` returns a :class:`GuardedTools` list (still JSON-serializable
and accepted by the OpenAI API unchanged) whose ``.call(name, args)`` /
``.dispatch(name, args)`` methods run Gate 2 (:func:`decide_tool`) before the
registered executor.  Because OpenAI tool schemas contain no callables, the
executor is supplied separately via ``executors={name: fn}``.

Every adapter is stdlib + ``gama_decision`` only — no new dependency.
"""
from __future__ import annotations

import copy
import functools
import inspect
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from ..decision_l0 import decide_tool, enabled

__all__ = [
    "ToolDenied",
    "GuardedTools",
    "guard_call",
    "guard_tools",
    "guard_tool_fn",
    "ON_DENY_MODES",
]

ON_DENY_MODES = ("raise", "skip", "return")


class ToolDenied(PermissionError):
    """Raised when the decision gate denies a tool call (``on_deny="raise"``)."""

    def __init__(self, tool: str, args: Any, decision: Mapping[str, Any]):
        self.tool = tool
        self.args = copy.deepcopy(args)
        self.decision = dict(decision)
        self.decision_hash = str(decision.get("decision_hash") or "")
        self.reason = str(decision.get("reason") or "")
        super().__init__(
            "gama_decision denied tool %r: %s (decision_hash=%s)"
            % (tool, self.reason, self.decision_hash or "-")
        )


def _check_on_deny(on_deny: str) -> str:
    mode = str(on_deny or "").strip().lower()
    if mode not in ON_DENY_MODES:
        raise ValueError(
            "on_deny must be one of %s, got %r" % (", ".join(ON_DENY_MODES), on_deny)
        )
    return mode


def _tool_name(spec: Mapping[str, Any]) -> str:
    fn = spec.get("function")
    if isinstance(fn, Mapping) and fn.get("name"):
        return str(fn["name"])
    if spec.get("name"):
        return str(spec["name"])
    raise ValueError("tool spec without a name: %r" % (spec,))


def _allowed_result(tool: str, args: Any, decision: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "ok": True,
        "status": "allowed",
        "decision": "allow",
        "tool": tool,
        "args": copy.deepcopy(args),
        "decision_hash": str(decision.get("decision_hash") or ""),
        "tier": decision.get("tier"),
        "risk": decision.get("risk"),
        "reason": decision.get("reason", ""),
        "latency_ms": decision.get("latency_ms"),
    }


def _denied_result(tool: str, args: Any, decision: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "ok": False,
        "status": "denied",
        "decision": "deny",
        "tool": tool,
        "args": copy.deepcopy(args),
        "decision_hash": str(decision.get("decision_hash") or ""),
        "tier": decision.get("tier"),
        "risk": decision.get("risk"),
        "reason": decision.get("reason", ""),
        "rule_id": decision.get("rule_id"),
        "latency_ms": decision.get("latency_ms"),
    }


def _needs_approval_result(tool: str, args: Any, decision: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "ok": False,
        "status": "needs_approval",
        "decision": "ask",
        "tool": tool,
        "args": copy.deepcopy(args),
        "decision_hash": str(decision.get("decision_hash") or ""),
        "tier": decision.get("tier"),
        "risk": decision.get("risk"),
        "reason": decision.get("reason", ""),
        "latency_ms": decision.get("latency_ms"),
    }


def _bypass_result(tool: str, args: Any) -> Dict[str, Any]:
    return {
        "ok": True,
        "status": "allowed",
        "decision": "allow",
        "tool": tool,
        "args": copy.deepcopy(args),
        "decision_hash": "",
        "tier": None,
        "risk": None,
        "reason": "gama_decision disabled (GAMA_DECISION_L0=0)",
        "bypass": True,
        "latency_ms": 0.0,
    }


def guard_call(
    tool: str,
    args: Optional[Mapping[str, Any]] = None,
    *,
    on_deny: str = "raise",
    user_text: Optional[str] = None,
    ctx: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Run Gate 2 for one call without executing anything.

    Returns a plain dict with ``status`` in ``allowed`` / ``denied`` /
    ``needs_approval``.  With ``on_deny="raise"`` a denial raises
    :class:`ToolDenied` (a ``PermissionError``) instead.  With
    ``on_deny="skip"`` a denial returns ``None`` so callers can skip execution.
    """
    mode = _check_on_deny(on_deny)
    name = str(tool or "").strip()
    if not name:
        raise ValueError("tool name is required")
    payload = copy.deepcopy(args) if isinstance(args, Mapping) else {}

    if not enabled():
        return _bypass_result(name, payload)

    req_ctx: Dict[str, Any] = dict(ctx or {})
    if user_text is not None:
        req_ctx["user_text"] = str(user_text)

    decision = decide_tool(name, payload, req_ctx)
    verdict = str(decision.get("decision") or decision.get("verdict") or "").lower()

    if verdict in ("deny", "block"):
        if mode == "raise":
            raise ToolDenied(name, payload, decision)
        if mode == "skip":
            return None
        return _denied_result(name, payload, decision)

    if verdict in ("ask", "needs_approval", "escalate") or decision.get("requires_escalation"):
        return _needs_approval_result(name, payload, decision)

    # "sandbox" is an allow-with-constraints verdict from Gate 1; Gate 2 only
    # emits allow/deny, but keep the mapping explicit for forward compatibility.
    return _allowed_result(name, payload, decision)


def guard_tool_fn(
    fn: Callable[..., Any],
    name: Optional[str] = None,
    *,
    on_deny: str = "raise",
    user_text: Optional[str] = None,
    ctx: Optional[Mapping[str, Any]] = None,
) -> Callable[..., Any]:
    """Wrap a plain callable so Gate 2 runs before it (framework agnostic)."""
    mode = _check_on_deny(on_deny)
    tool_name = str(name or getattr(fn, "__name__", "") or "").strip()
    if not tool_name:
        raise ValueError("name is required for an anonymous callable")

    @functools.wraps(fn)
    def guarded(*f_args: Any, **kwargs: Any) -> Any:
        call_args: Dict[str, Any]
        try:
            bound = inspect.signature(fn).bind(*f_args, **kwargs)
            call_args = dict(bound.arguments)
        except (TypeError, ValueError):
            call_args = dict(kwargs) if kwargs else ({"value": f_args[0]} if f_args else {})
        result = guard_call(
            tool_name, call_args, on_deny=mode, user_text=user_text, ctx=ctx
        )
        if result is None:
            return None
        if not result["ok"]:
            return result
        return fn(*f_args, **kwargs)

    return guarded


class GuardedTools(list):
    """List of OpenAI tool schemas with a guarded dispatcher.

    The list itself stays valid OpenAI JSON (no callables, no extra keys unless
    ``annotate=True``).  Guard configuration and executors live on the
    container, so the same object can be sent to the model and used to execute.
    """

    def __init__(
        self,
        specs: Sequence[Dict[str, Any]],
        *,
        on_deny: str = "raise",
        user_text: Optional[str] = None,
        ctx: Optional[Mapping[str, Any]] = None,
        executors: Optional[Mapping[str, Callable[..., Any]]] = None,
    ) -> None:
        super().__init__(specs)
        self.on_deny = _check_on_deny(on_deny)
        self.user_text = user_text
        self.ctx = dict(ctx or {})
        self.executors: Dict[str, Callable[..., Any]] = dict(executors or {})
        self._names = {_tool_name(spec) for spec in specs}

    # -- introspection -----------------------------------------------------
    @property
    def tool_names(self) -> List[str]:
        return [_tool_name(spec) for spec in self]

    def spec(self, name: str) -> Dict[str, Any]:
        for item in self:
            if _tool_name(item) == name:
                return item
        raise KeyError("unknown tool %r (known: %s)" % (name, ", ".join(sorted(self._names))))

    # -- guarded execution -------------------------------------------------
    def check(
        self,
        name: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        on_deny: Optional[str] = None,
        user_text: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if name not in self._names:
            raise KeyError(
                "unknown tool %r (known: %s)" % (name, ", ".join(sorted(self._names)))
            )
        return guard_call(
            name,
            args,
            on_deny=on_deny or self.on_deny,
            user_text=user_text if user_text is not None else self.user_text,
            ctx=self.ctx,
        )

    def call(
        self,
        name: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        on_deny: Optional[str] = None,
        user_text: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Guard then execute ``executors[name]`` when the call is allowed."""
        result = self.check(name, args, on_deny=on_deny, user_text=user_text)
        if result is None or not result["ok"]:
            return result
        fn = self.executors.get(name)
        if fn is None:
            result["executed"] = False
            result["result"] = None
            return result
        payload = result.get("args") or {}
        result["executed"] = True
        result["result"] = _invoke(fn, payload)
        return result

    dispatch = call


def _invoke(fn: Callable[..., Any], args: Any) -> Any:
    if not isinstance(args, Mapping):
        return fn(args)
    try:
        inspect.signature(fn).bind(**args)
    except TypeError:
        return fn(args)
    return fn(**args)


def guard_tools(
    tools: Iterable[Mapping[str, Any]],
    on_deny: str = "raise",
    *,
    user_text: Optional[str] = None,
    ctx: Optional[Mapping[str, Any]] = None,
    executors: Optional[Mapping[str, Callable[..., Any]]] = None,
    annotate: bool = False,
) -> GuardedTools:
    """Return a guarded copy of an OpenAI ``tools=[...]`` array.

    ``on_deny``: ``"raise"`` -> ``PermissionError``; ``"return"`` -> structured
    denial dict; ``"skip"`` -> ``None`` (caller skips execution).

    ``annotate=True`` adds a JSON-safe ``x-gama-guard`` marker to each schema.
    Leave it off (default) when the array is sent to the OpenAI API as-is.
    """
    mode = _check_on_deny(on_deny)
    specs: List[Dict[str, Any]] = []
    seen = set()
    for raw in tools:
        if not isinstance(raw, Mapping):
            raise TypeError("each tool must be a dict, got %r" % (type(raw).__name__,))
        spec = copy.deepcopy(dict(raw))
        name = _tool_name(spec)
        if name in seen:
            raise ValueError("duplicate tool name %r" % name)
        seen.add(name)
        if annotate:
            spec["x-gama-guard"] = {"version": 1, "tool": name, "on_deny": mode}
        specs.append(spec)
    return GuardedTools(
        specs, on_deny=mode, user_text=user_text, ctx=ctx, executors=executors
    )
