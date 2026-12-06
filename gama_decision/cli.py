# -*- coding: utf-8 -*-
"""Single entry point for the packaged command line tools.

    gama-decision <command> [args...]

Every command is a thin dispatcher over an existing module; the module's own
``main()`` keeps its behaviour and ``--help``. Nothing here duplicates logic.
"""
import importlib
import runpy
import sys

from . import __version__

# name -> (help, module, how the module's entry point is called)
#   "argv"     main(argv) accepts an argument list
#   "sysargv"  main() reads sys.argv (no argument list)
#   "module"   no main(); run the module as __main__ (script style)
COMMANDS = {
    "mcda": (
        "MCDA layer: score, validate, decide, sensitivity, falsify",
        "gama_decision.mcda",
        "argv",
    ),
    "ledger": (
        "Hash-chained decision ledger: log, resolve, stats, verify",
        "gama_decision.ledger",
        "argv",
    ),
    "maturity": (
        "Agent-ladder maturity: which rung this repository can prove, with evidence",
        "gama_decision.maturity",
        "argv",
    ),
    "eval": (
        "ECE/Brier evaluation and temperature scaling",
        "gama_decision.eval_adapter_ece",
        "argv",
    ),
    "calibration": (
        "Calibration report (Brier, ECE, reliability diagram)",
        "gama_decision.calibration_evaluator",
        "sysargv",
    ),
    "dpo-near-miss": (
        "Near-miss DPO dataset generation from receipt logs",
        "gama_decision.dpo_near_miss",
        "argv",
    ),
    "dpo-dataset": (
        "DPO dataset generation from the receipts database",
        "gama_decision.dpo_dataset_generator",
        "module",
    ),
    "tier": (
        "Run a command in the strongest installed sandbox backend",
        "gama_decision.tier_router",
        "sysargv",
    ),
    "runtime": (
        "Pick a sandbox runtime from the measured table (runc/gVisor/Firecracker)",
        "gama_decision.runtime",
        "sysargv",
    ),
    "sufficiency": (
        "Answer / clarify / abstain from a sufficiency probability",
        "gama_decision.sufficiency_cli",
        "argv",
    ),
    "judge-calibration": (
        "ECE/Brier of a judge before you trust its threshold",
        "gama_decision.judge_calibration",
        "argv",
    ),
    "retrieve": (
        "Closest past decisions from a JSONL log (advisory, not a verdict)",
        "gama_decision.retrieval",
        "argv",
    ),
    "receipt": (
        "Receipts: verify a receipt offline, or walk a chain",
        "gama_decision.receipt_cli",
        "argv",
    ),
    "policy": (
        "Policy in a file: validate, or evaluate one tool call",
        "gama_decision.policy_cli",
        "argv",
    ),
    "log": (
        "Decision log: verify the hash chain, or tail entries",
        "gama_decision.log_cli",
        "argv",
    ),
    "bench-mcp": (
        "Latency of the MCP path over a real stdio server (p50/p95/p99)",
        "gama_decision.bench_mcp",
        "argv",
    ),
    "bench": (
        "Latency benchmark for the L0 gate (p50/p95/p99, no LLM calls)",
        "gama_decision.bench",
        "sysargv",
    ),
    "replay": (
        "Replay a decision across independent processes; prove stable decision_hash",
        "gama_decision.replay",
        "argv",
    ),
}

USAGE = """\
gama-decision {version} — three-gate decision runtime for agents

Usage:
  gama-decision <command> [args...]
  gama-decision --version
  gama-decision --help

Commands:
{commands}

Run `gama-decision <command> --help` for the arguments of a command.
The library API is `from gama_decision import decide_request, decide_tool, verify_evidence`.
"""


def _usage() -> str:
    width = max(len(name) for name in COMMANDS)
    lines = ["  %-*s  %s" % (width, name, help_text) for name, (help_text, _, _) in COMMANDS.items()]
    return USAGE.format(version=__version__, commands="\n".join(lines))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if not argv or argv[0] in ("-h", "--help", "help"):
        print(_usage(), end="")
        return 0 if argv else 2

    if argv[0] in ("-V", "--version", "version"):
        print("gama-decision %s" % __version__)
        return 0

    command, rest = argv[0], argv[1:]
    entry = COMMANDS.get(command)
    if entry is None:
        sys.stderr.write("gama-decision: unknown command %r\n\n" % command)
        sys.stderr.write(_usage())
        return 2

    _, dotted, style = entry
    module = importlib.import_module(dotted)

    if style == "argv":
        result = module.main(rest)
    elif style == "sysargv":
        saved = sys.argv
        sys.argv = ["gama-decision %s" % command] + rest
        try:
            result = module.main()
        finally:
            sys.argv = saved
    else:
        saved = sys.argv
        sys.argv = ["gama-decision %s" % command] + rest
        try:
            runpy.run_module(dotted, run_name="__main__", alter_sys=True)
            result = 0
        finally:
            sys.argv = saved

    return 0 if result is None else int(result)


if __name__ == "__main__":
    sys.exit(main())
