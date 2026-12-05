# -*- coding: utf-8 -*-
"""Adapters for putting the Gate 2 tool gate in front of real agent frameworks.

Both adapters are optional-dependency free: stdlib + ``gama_decision`` only.

    from gama_decision.adapters.openai_tools import guard_tools
    from gama_decision.adapters.langgraph import GuardedToolNode
"""
from .openai_tools import (
    ON_DENY_MODES,
    GuardedTools,
    ToolDenied,
    guard_call,
    guard_tool_fn,
    guard_tools,
)
from .langgraph import (
    GuardedToolNode,
    LangGraphNotInstalled,
    available as langgraph_available,
)

__all__ = [
    "ON_DENY_MODES",
    "GuardedTools",
    "ToolDenied",
    "guard_call",
    "guard_tool_fn",
    "guard_tools",
    "GuardedToolNode",
    "LangGraphNotInstalled",
    "langgraph_available",
]
