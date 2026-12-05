# -*- coding: utf-8 -*-
"""GAMA Decision OS — Apache-2.0 core.

Three-gate decision runtime:
  Gate 1  decide_request()  pre-action decision envelope (tier, verdict, route)
  Gate 2  decide_tool()     in-action tool gate (allow / sandbox / ask / deny)
  Gate 3  verify_evidence() post-action evidence receipt (proof of success)
"""
from .decision_l0 import (
    apply_prefix_stable_v1,
    decide_request,
    decide_tool,
    enabled,
    extract_dsf_slots,
    speculative_evaluate,
    status,
    verify_evidence,
)
from .decision_context import extract_compressed_context
from .policy import Policy, PolicyError, evaluate_with_policy, load_policy, parse_policy
from .decision_log import DecisionLog, log_decision, read_entries, verify_log
from .adapters import guard_tools, guard_call, GuardedTools, ToolDenied
from .pipeline import DecisionPipeline, build_question
from .judge_calibration import calibrate
from .sufficiency import AnswerGate
from .runtime import choose_runtime, sandbox_plan
from .effect_probe import FileProbe, SQLiteProbe, ChainProbe, run_probed, verify_receipt
from .tier_router import route as route_sandbox, run_routed
from .receipt_compat import wrap as wrap_receipt, verify as verify_envelope
from .witness import countersign, verify_witnesses, generate_key
from .retrieval import DecisionMemory, rrf

__version__ = "1.14.0"

# MCDA is exported lazily so `python -m gama_decision.mcda` does not import the
# module twice (which makes runpy emit a RuntimeWarning).
_MCDA_EXPORTS = {
    "MCADCriterion": "Criterion",
    "MCADecision": "Decision",
    "MCDAOption": "Option",
    "validate_mcda": "validate",
    "score_mcda": "score",
    "sensitivity_mcda": "sensitivity",
    "falsify_options": "falsify",
    "decide_mcda": "decide",
}


def __getattr__(name):
    if name in _MCDA_EXPORTS:
        from . import mcda

        return getattr(mcda, _MCDA_EXPORTS[name])
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


__all__ = [
    "DecisionMemory",
    "rrf",
    "countersign",
    "verify_witnesses",
    "generate_key",
    "wrap_receipt",
    "verify_envelope",
    "route_sandbox",
    "run_routed",
    "FileProbe",
    "SQLiteProbe",
    "ChainProbe",
    "run_probed",
    "verify_receipt",
    "choose_runtime",
    "sandbox_plan",
    "AnswerGate",
    "calibrate",
    "DecisionPipeline",
    "build_question",
    "load_policy",
    "parse_policy",
    "Policy",
    "PolicyError",
    "evaluate_with_policy",
    "DecisionLog",
    "log_decision",
    "verify_log",
    "read_entries",
    "guard_tools",
    "guard_call",
    "GuardedTools",
    "ToolDenied",
    "decide_request",
    "decide_tool",
    "verify_evidence",
    "extract_dsf_slots",
    "speculative_evaluate",
    "apply_prefix_stable_v1",
    "extract_compressed_context",
    "enabled",
    "status",
    "MCADCriterion",
    "MCADecision",
    "MCDAOption",
    "validate_mcda",
    "score_mcda",
    "sensitivity_mcda",
    "falsify_options",
    "decide_mcda",
    "__version__",
]
