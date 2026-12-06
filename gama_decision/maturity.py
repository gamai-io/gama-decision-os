# -*- coding: utf-8 -*-
"""Maturity with evidence: which rung of the agent ladder this repository can *prove*.

The ladder that circulates as "LLM → RAG → Agent → Agentic AI" counts capabilities, and capabilities are
cheap to claim. This module asks the question a buyer should ask: for each rung, what can you show?

A level is claimed in a manifest (`evidence.yaml` or `evidence.json`) and each claim lists evidence: paths that
must exist and, where the claim is about behaviour, test names that must exist in the repository. The module
then compares the claim with code signals it can find; the verified level is the lower of the two, and any
claim without resolvable evidence is reported as unproven rather than counted.

    gama-decision maturity . --json
    gama-decision maturity /path/to/repo --manifest evidence.yaml

Exit codes: 0 the claimed level is fully proven, 2 a claim has no evidence or the code does not support it,
1 the manifest or the path is unusable.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LEVELS = [
    ("L1", "model", "an LLM client is wired"),
    ("L2", "retrieval", "retrieval over documents"),
    ("L3", "gate", "tool calls pass a decision gate and produce a receipt"),
    ("L4", "coordination", "more than one agent/worker, each with its own receipt"),
    ("L5", "witness", "an independent witness and a ledger with resolved outcomes"),
]

# Call-shaped signals, in code only. A changelog that says "receipt" is not a receipt.
SIGNALS = {
    "model": [r"(openai\.|anthropic\.|ollama|vllm)[^\n]{0,60}(client|api|url|chat)",
              r"(chat\.completions\.create|/v1/chat/completions)"],
    "retrieval": [r"(embedding|faiss|qdrant|chroma|fts5|bm25)[^\n]{0,60}(search|index|query)",
                  r"(hybrid_search|semantic_search|rrf)\("],
    "gate": [r"\b(decide_tool|decide_request|evaluate_with_policy)\(",
             r"\b(policy|guard)\.(evaluate|check|enforce)\("],
    "receipt": [r"\b(receipt_hash|verify_evidence|evidence\.add)\b", r"\b(prev_hash|chain_hash)\b"],
    "coordination": [r"\b(orchestrat|fan_?out|subagent|swarm|worker_pool)\(",
                     r"\b(dag|graph)\.(run|execute|submit)\("],
    "witness": [r"witness[^\n]{0,40}(sign|verify|post|countersign)", r"\b(countersign|attestation)\("],
    "ledger": [r"ledger[^\n]{0,40}(append|log|resolve|write)", r"\b(append_only|decision_log)\b"],
}

CODE_SUFFIXES = {".py", ".ts", ".js", ".go", ".rs"}
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache"}

# Each rung needs the previous one *and* its own mechanism; L3+ also needs a receipt, because an action without
# a receipt is exactly the gap this module exists to expose.
REQUIRED = {
    "L1": ("model",),
    "L2": ("model", "retrieval"),
    "L3": ("model", "gate", "receipt"),
    "L4": ("model", "gate", "receipt", "coordination"),
    "L5": ("model", "gate", "receipt", "coordination", "witness", "ledger"),
}


class ManifestError(ValueError):
    """Raised when the manifest is unreadable or names a level that does not exist."""


def _load_manifest_text(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # optional, like mcda
        except Exception as exc:  # noqa: BLE001 - a missing optional dependency is the caller's context
            raise ManifestError("reading %s needs PyYAML (%s); use evidence.json instead" % (path.name, exc))
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ManifestError("manifest must be an object with a `levels` list")
    return data


def load_manifest(path: str | Path) -> dict:
    path = Path(path)
    try:
        data = _load_manifest_text(path)
    except (OSError, ValueError) as exc:  # json.JSONDecodeError is a ValueError
        raise ManifestError("cannot read %s: %s" % (path, exc)) from exc
    levels = {}
    for entry in data.get("levels") or []:
        level = str(entry.get("level") or "").strip().upper()
        if level not in REQUIRED:
            raise ManifestError("unknown level %r in %s" % (level, path))
        levels[level] = {
            "evidence": [str(item) for item in (entry.get("evidence") or [])],
            "tests": [str(item) for item in (entry.get("tests") or [])],
            "note": str(entry.get("note") or ""),
        }
    return {"claimed": str(data.get("claimed") or "").upper(), "levels": levels, "source": str(path)}


def code_signals(root: Path, limit: int = 600) -> dict:
    compiled = {name: [re.compile(p, re.I) for p in patterns] for name, patterns in SIGNALS.items()}
    found: dict[str, list] = {}
    read = 0
    for path in sorted(root.rglob("*")):
        if read >= limit:
            break
        if not path.is_file() or path.suffix not in CODE_SUFFIXES:
            continue
        if any(part in SKIP for part in path.parts):
            continue
        if path.name == "maturity.py":       # this module names every mechanism it looks for
            continue
        if path.stat().st_size > 2_000_000:
            continue
        read += 1
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, patterns in compiled.items():
            for pattern in patterns:
                match = pattern.search(text)
                if match:
                    line = text.count("\n", 0, match.start()) + 1
                    found.setdefault(name, []).append("%s:%d" % (path.relative_to(root), line))
    return found


def _tests_present(root: Path, names) -> tuple[list, list]:
    """A named test must exist as `def <name>` somewhere under tests/."""
    present, missing = [], []
    corpus = []
    tests_dir = root / "tests"
    if tests_dir.is_dir():
        for path in tests_dir.rglob("*.py"):
            try:
                corpus.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    blob = "\n".join(corpus)
    for name in names:
        if re.search(r"def\s+%s\s*\(" % re.escape(name), blob):
            present.append(name)
        else:
            missing.append(name)
    return present, missing


def assess(root: str | Path, manifest: dict | None = None) -> dict:
    root = Path(root).resolve()
    signals = code_signals(root)
    # a rung is supported by code only when *every* mechanism it needs is present
    supported = [level for level, mechs in REQUIRED.items() if all(signals.get(m) for m in mechs)]
    candidate = supported[-1] if supported else "L0"

    claimed = (manifest or {}).get("claimed") or ""
    verified = candidate
    unproven, checked = [], []
    if manifest:
        for level, spec in sorted(manifest["levels"].items()):
            missing_files = [item for item in spec["evidence"] if not (root / item).exists()]
            present_tests, missing_tests = _tests_present(root, spec["tests"])
            ok = not missing_files and not missing_tests
            checked.append({"level": level, "evidence": spec["evidence"], "tests_present": present_tests,
                            "missing_files": missing_files, "missing_tests": missing_tests, "ok": ok})
            if not ok:
                unproven.append({"level": level, "missing_files": missing_files,
                                 "missing_tests": missing_tests})
        # the verified level is the highest claimed rung whose own evidence and code both hold
        supported_order = [level for level, _mechanism, _what in LEVELS]
        limit = supported_order.index(candidate) if candidate in supported_order else -1
        best = "L0"
        for level in supported_order[: limit + 1]:
            spec = manifest["levels"].get(level)
            if spec is None:
                break
            entry = next(item for item in checked if item["level"] == level)
            if not entry["ok"]:
                break
            best = level
        verified = best

    return {"root": str(root), "candidate": candidate, "claimed": claimed or None, "verified": verified,
            "unproven": unproven, "checked": checked,
            "signals": {name: hits[:3] for name, hits in signals.items()},
            "levels": [{"level": level, "mechanism": mech, "what": what} for level, mech, what in LEVELS],
            "ok": bool(not manifest or (claimed and verified == claimed and not unproven))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="gama-decision maturity",
                                     description="Which rung of the agent ladder this repository can prove.")
    parser.add_argument("path", nargs="?", default=".", help="repository to assess")
    parser.add_argument("--manifest", help="evidence.yaml / evidence.json (default: the one in the repo, if any)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    root = Path(args.path)
    if not root.is_dir():
        print(json.dumps({"ok": False, "error": "%s is not a directory" % root}))
        return 1
    manifest_path = Path(args.manifest) if args.manifest else None
    if manifest_path is None:
        for name in ("evidence.yaml", "evidence.yml", "evidence.json"):
            candidate_path = root / name
            if candidate_path.exists():
                manifest_path = candidate_path
                break
    manifest = None
    if manifest_path is not None:
        try:
            manifest = load_manifest(manifest_path)
        except ManifestError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1

    report = assess(root, manifest)
    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=False))
        return 0 if report["ok"] or manifest is None else 2

    print("%s" % report["root"])
    print("  code supports : %s" % report["candidate"])
    if manifest:
        print("  claimed       : %s   (manifest %s)" % (report["claimed"] or "-", manifest["source"]))
        print("  verified      : %s" % report["verified"])
        for entry in report["checked"]:
            mark = "ok  " if entry["ok"] else "FAIL"
            print("    %s %s  evidence=%d  tests=%d" % (mark, entry["level"], len(entry["evidence"]),
                                                         len(entry["tests_present"])))
            for item in entry["missing_files"]:
                print("         missing file: %s" % item)
            for item in entry["missing_tests"]:
                print("         missing test: %s" % item)
    else:
        print("  no manifest: this is a candidate from code, not a claim")
    for name, hits in sorted(report["signals"].items()):
        print("  %-12s %s" % (name, ", ".join(hits[:2])))
    return 0 if report["ok"] or manifest is None else 2


if __name__ == "__main__":
    sys.exit(main())
