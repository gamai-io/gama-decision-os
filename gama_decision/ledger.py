#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Append-only decision ledger: pick -> record -> resolve -> calibrate.

`mcda.py` answers "which option should we run?".  This module closes the loop:

  - `log(decision, result)` appends a `decision` record to a JSONL file.
  - `resolve(decision_id, option_id, outcome)` appends a `resolution` record
    later, when reality answers.  The original record is never touched.
  - `stats(path)` reports, per decision, whether the winner was confirmed or
    rejected, plus calibration split by margin (< 0.5 vs >= 0.5).
  - `verify_chain(path)` recomputes every record hash and the `prev_sha256`
    link, so a single edited byte breaks verification.

The file is hash-chained: each record carries
`sha256 = SHA-256(canonical_json(record without sha256))` and
`prev_sha256 = sha256` of the record before it (null for the first one).
Records are written as canonical JSON (sorted keys, no extra whitespace), so
even whitespace edits are detectable.

Standard library only. Python 3.9+.

Usage:
    python3 -m gama_decision.ledger log     --input decision.json --json
    python3 -m gama_decision.ledger resolve --decision-id D --option A \
        --outcome verified --evidence "signed contract #123" --json
    python3 -m gama_decision.ledger stats   --json
    python3 -m gama_decision.ledger verify  --json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .mcda import Decision, coerce_decision, decide as mcda_decide, load_decision

try:  # POSIX cross-process locking; on Windows we fall back to the thread lock
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows only
    _fcntl = None

__all__ = [
    "DEFAULT_PATH",
    "DEFAULT_STALE_DAYS",
    "SMALL_MARGIN",
    "OUTCOMES",
    "LedgerError",
    "canonical_json",
    "log",
    "resolve",
    "stats",
    "verify_chain",
    "read_records",
    "main",
]

DEFAULT_PATH = "decisions.jsonl"
ENV_PATH = "GAMA_DECISION_LEDGER"
DEFAULT_STALE_DAYS = 90
SMALL_MARGIN = 0.5
OUTCOMES = ("verified", "rejected", "unknown")

_LOCK = threading.Lock()


class LedgerError(ValueError):
    """Raised when the ledger is unreadable, broken or the call is invalid."""


# ---------------------------------------------------------------------------
# Canonical JSON + hashing
# ---------------------------------------------------------------------------
def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, UTF-8 friendly."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_obj(obj: Any) -> str:
    return _sha256_text(canonical_json(obj))


def _seal(record: Mapping[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "sha256"}
    return _sha256_obj(body)


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------
def _iso(ts: Optional[Any] = None) -> str:
    if ts is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(ts, datetime):
        dt = ts
    elif isinstance(ts, str):
        return ts
    else:
        raise TypeError("ts must be None, a datetime or an ISO string")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_ts(text: Optional[Any]) -> Optional[datetime]:
    if not text or not isinstance(text, str):
        return None
    value = text.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _age_days(ts: Optional[str], now: datetime) -> Optional[float]:
    parsed = _parse_ts(ts)
    if parsed is None:
        return None
    return (now - parsed).total_seconds() / 86400.0


# ---------------------------------------------------------------------------
# Path + raw IO
# ---------------------------------------------------------------------------
def _resolve_path(path: Optional[Any] = None) -> str:
    if path is None:
        path = os.environ.get(ENV_PATH) or DEFAULT_PATH
    return os.path.expanduser(os.fspath(path))


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return b""


def _kind(record: Mapping[str, Any]) -> str:
    kind = record.get("type")
    if kind:
        return str(kind)
    return "resolution" if "decision_id" in record else "decision"


def _verify_text(text: str) -> Tuple[bool, Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Check a whole ledger text. Returns (ok, first_violation, parsed_records)."""
    if not text or not text.strip():
        return True, None, []

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    prev: Optional[str] = None
    records: List[Dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            return False, {"line": number, "reason": "blank_line"}, records
        try:
            record = json.loads(line)
        except ValueError:
            return False, {"line": number, "reason": "invalid_json"}, records
        if not isinstance(record, dict):
            return False, {"line": number, "reason": "not_an_object"}, records

        stored = record.get("sha256")
        if not isinstance(stored, str) or not stored:
            return False, {"line": number, "reason": "missing_sha256", "id": record.get("id")}, records
        if _seal(record) != stored:
            return False, {"line": number, "reason": "hash_mismatch", "id": record.get("id")}, records
        if record.get("prev_sha256") != prev:
            return False, {"line": number, "reason": "chain_mismatch", "id": record.get("id")}, records
        # We always write canonical JSON, so any formatting edit is tampering too.
        if canonical_json(record) != line:
            return False, {"line": number, "reason": "non_canonical_line", "id": record.get("id")}, records

        prev = stored
        records.append(record)
    return True, None, records


def read_records(path: Optional[Any] = None) -> List[Dict[str, Any]]:
    """Read every record. Raises LedgerError on bad UTF-8, bad JSON or a bad chain."""
    resolved = _resolve_path(path)
    data = _read_bytes(resolved)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise LedgerError("ledger is not valid UTF-8: %s" % resolved)
    ok, violation, records = _verify_text(text)
    if not ok:
        raise LedgerError(
            "ledger is broken at line %s (%s): %s"
            % (violation.get("line"), violation.get("reason"), resolved)
        )
    return records


def verify_chain(path: Optional[Any] = None) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Recompute hashes and links. Returns (ok, first_violation or None)."""
    resolved = _resolve_path(path)
    data = _read_bytes(resolved)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = data[: exc.start].count(b"\n") + 1
        return False, {"line": line, "reason": "invalid_utf8"}
    ok, violation, _ = _verify_text(text)
    return ok, violation


def _append(record: Dict[str, Any], path: Optional[Any] = None) -> Dict[str, Any]:
    """Seal `record` against the current tail and append it as one line."""
    resolved = _resolve_path(path)
    parent = os.path.dirname(os.path.abspath(resolved))
    if parent:
        os.makedirs(parent, exist_ok=True)

    record.pop("sha256", None)
    record.pop("prev_sha256", None)

    with _LOCK:
        with open(resolved, "a+", encoding="utf-8", newline="\n") as handle:
            if _fcntl is not None:
                _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
            try:
                handle.seek(0)
                existing = handle.read()
                ok, violation, records = _verify_text(existing)
                if not ok:
                    raise LedgerError(
                        "refusing to append to a broken ledger at line %s (%s)"
                        % (violation.get("line"), violation.get("reason"))
                    )
                record["prev_sha256"] = records[-1]["sha256"] if records else None
                record["sha256"] = _seal(record)
                handle.seek(0, os.SEEK_END)
                if existing and not existing.endswith("\n"):
                    handle.write("\n")
                handle.write(canonical_json(record) + "\n")
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:  # pragma: no cover - exotic filesystems
                    pass
            finally:
                if _fcntl is not None:
                    _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
    return record


# ---------------------------------------------------------------------------
# Decision / result views
# ---------------------------------------------------------------------------
def _looks_like_result(obj: Any) -> bool:
    return isinstance(obj, Mapping) and "winner" in obj and "ranking" in obj


def _decision_view(decision: Any) -> Optional[Dict[str, Any]]:
    """Normalize an MCDA decision (dict or dataclass) into a plain hashable dict."""
    if decision is None:
        return None
    if not isinstance(decision, Decision) and not (
        isinstance(decision, Mapping) and ("criteria" in decision or "options" in decision)
    ):
        return None
    try:
        d = coerce_decision(decision)
    except (TypeError, ValueError):
        return None
    return {
        "id": d.id,
        "title": d.title,
        "horizon_days": d.horizon_days,
        "criteria": [
            {"id": c.id, "name": c.name, "weight": c.weight, "direction": c.direction}
            for c in d.criteria
        ],
        "options": [
            {"id": o.id, "name": o.name, "scores": dict(o.scores)} for o in d.options
        ],
        "falsifiers": dict(d.falsifiers),
    }


def _result_options(result: Mapping[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for row in result.get("ranking") or []:
        if isinstance(row, Mapping):
            out.append({"id": row.get("id"), "name": row.get("name") or row.get("id")})
    return out


def _result_falsifiers(result: Mapping[str, Any]) -> Dict[str, str]:
    raw = result.get("falsifiers")
    if isinstance(raw, Mapping):
        return {str(k): str(v) for k, v in raw.items()}
    out: Dict[str, str] = {}
    for item in raw or []:
        if isinstance(item, Mapping) and item.get("option_id"):
            out[str(item["option_id"])] = str(item.get("falsifier") or "")
    return out


def _result_weights(result: Mapping[str, Any]) -> Dict[str, Any]:
    contributions = result.get("contributions")
    if isinstance(contributions, Mapping) and contributions:
        first = next(iter(contributions.values()))
        if isinstance(first, Mapping):
            weights = {}
            for criterion_id, details in first.items():
                if isinstance(details, Mapping):
                    weights[str(criterion_id)] = details.get("weight")
            return weights
    return {}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def log(
    decision: Any,
    result: Optional[Mapping[str, Any]] = None,
    path: Optional[Any] = None,
    note: str = "",
    ts: Optional[Any] = None,
) -> Dict[str, Any]:
    """Append a decision record. `result` defaults to running mcda.decide(decision).

    Accepts either `log(decision, result)` or `log(result)` / `log(decision)`.
    """
    if result is None:
        if _looks_like_result(decision):
            result, decision = decision, None
        else:
            result = mcda_decide(decision)
    if not isinstance(result, Mapping):
        raise LedgerError("result must be a mapping (output of mcda.decide)")

    winner = result.get("winner")
    ranking = result.get("ranking")
    margin = result.get("margin")
    if winner is None or ranking is None or margin is None:
        raise LedgerError("result needs winner, ranking and margin (run mcda.decide first)")

    view = _decision_view(decision)
    payload: Any = view if view is not None else result

    if view is not None:
        decision_id = view.get("id") or result.get("decision_id") or ""
        options = [{"id": o["id"], "name": o["name"]} for o in view.get("options") or []]
        criteria_weights = {c["id"]: c["weight"] for c in view.get("criteria") or []}
        falsifiers = dict(view.get("falsifiers") or {})
    else:
        decision_id = result.get("decision_id") or (result.get("id") if _looks_like_result(result) else "") or ""
        options = _result_options(result)
        criteria_weights = _result_weights(result)
        falsifiers = _result_falsifiers(result)

    if not decision_id:
        raise LedgerError("decision id is required")

    record = {
        "type": "decision",
        "id": str(decision_id),
        "ts_utc": _iso(ts),
        "input_sha256": _sha256_obj(payload),
        "ranking": ranking,
        "winner": winner,
        "margin": margin,
        "options": options,
        "criteria_weights": criteria_weights,
        "falsifiers": falsifiers,
        "note": note or "",
    }
    return _append(record, path)


def _find_decision(records: Sequence[Mapping[str, Any]], decision_id: str) -> Optional[Mapping[str, Any]]:
    found = None
    for record in records:
        if _kind(record) == "decision" and record.get("id") == decision_id:
            found = record
    return found


def resolve(
    decision_id: str,
    option_id: str,
    outcome: str,
    evidence: str = "",
    path: Optional[Any] = None,
    ts: Optional[Any] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Append a resolution for `decision_id`. Never edits the decision record."""
    if outcome not in OUTCOMES:
        raise LedgerError(
            "outcome must be one of %s, got %r" % (", ".join(OUTCOMES), outcome)
        )
    if not decision_id:
        raise LedgerError("decision_id is required")

    records = read_records(path)
    decision = _find_decision(records, decision_id)
    if decision is None:
        raise LedgerError("decision %r is not in the ledger" % decision_id)

    known = {
        str(o.get("id"))
        for o in decision.get("options") or []
        if isinstance(o, Mapping) and o.get("id")
    }
    if known and option_id not in known:
        raise LedgerError(
            "option %r is not part of decision %r (known: %s)"
            % (option_id, decision_id, ", ".join(sorted(known)))
        )

    if isinstance(evidence, Mapping):
        evidence_text = canonical_json(evidence)
    elif evidence is None:
        evidence_text = ""
    else:
        evidence_text = str(evidence)

    seq = 1 + sum(
        1
        for record in records
        if _kind(record) == "resolution" and record.get("decision_id") == decision_id
    )
    resolution = {
        "type": "resolution",
        "id": "%s:res:%d" % (decision_id, seq),
        "decision_id": str(decision_id),
        "decision_sha256": decision.get("sha256"),
        "option_id": str(option_id),
        "is_winner": str(option_id) == str(decision.get("winner")),
        "ts_utc": _iso(ts),
        "outcome": outcome,
        "fired": outcome == "rejected",
        "falsifier": str((decision.get("falsifiers") or {}).get(option_id, "")),
        "evidence": evidence_text,
        "evidence_sha256": _sha256_text(evidence_text) if evidence_text else None,
        "note": note or "",
    }
    return _append(resolution, path)


def stats(
    path: Optional[Any] = None,
    stale_days: int = DEFAULT_STALE_DAYS,
    now: Optional[Any] = None,
) -> Dict[str, Any]:
    """Per-decision outcome status + calibration by margin bucket + stale list."""
    resolved_path = _resolve_path(path)
    records = read_records(resolved_path)

    latest: Dict[str, Mapping[str, Any]] = {}
    order: List[str] = []
    resolutions: List[Mapping[str, Any]] = []
    for record in records:
        kind = _kind(record)
        if kind == "decision":
            decision_id = record.get("id")
            if decision_id not in latest:
                order.append(decision_id)
            latest[decision_id] = record
        elif kind == "resolution":
            resolutions.append(record)

    if isinstance(now, str):
        now_dt = _parse_ts(now) or datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        now_dt = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    else:
        now_dt = datetime.now(timezone.utc)

    decisions: List[Dict[str, Any]] = []
    for decision_id in order:
        record = latest[decision_id]
        winner = record.get("winner")
        mine = [r for r in resolutions if r.get("decision_id") == decision_id]
        verdicts = [
            r
            for r in mine
            if r.get("option_id") == winner and r.get("outcome") in ("verified", "rejected")
        ]
        last = verdicts[-1] if verdicts else None
        if last is None:
            status, confirmed = "pending", None
        elif last.get("outcome") == "verified":
            status, confirmed = "confirmed", True
        else:
            status, confirmed = "rejected", False

        try:
            margin = float(record.get("margin") or 0.0)
        except (TypeError, ValueError):
            margin = 0.0
        age = _age_days(record.get("ts_utc"), now_dt)

        decisions.append(
            {
                "id": decision_id,
                "ts_utc": record.get("ts_utc"),
                "winner": winner,
                "margin": margin,
                "status": status,
                "confirmed": confirmed,
                "resolved": confirmed is not None,
                "age_days": round(age, 3) if age is not None else None,
                "resolutions": len(mine),
                "outcomes": [
                    {
                        "option_id": r.get("option_id"),
                        "outcome": r.get("outcome"),
                        "fired": bool(r.get("fired")),
                        "ts_utc": r.get("ts_utc"),
                    }
                    for r in mine
                ],
            }
        )

    def bucket(predicate) -> Dict[str, Any]:
        selected = [
            item for item in decisions if item["confirmed"] is not None and predicate(item["margin"])
        ]
        confirmed = sum(1 for item in selected if item["confirmed"])
        rejected = len(selected) - confirmed
        return {
            "decisions": len(selected),
            "confirmed": confirmed,
            "rejected": rejected,
            "confirm_rate": round(confirmed / len(selected), 6) if selected else None,
        }

    calibration = {
        "margin_threshold": SMALL_MARGIN,
        "thin": dict(bucket(lambda margin: margin < SMALL_MARGIN), bucket="margin < 0.5"),
        "wide": dict(bucket(lambda margin: margin >= SMALL_MARGIN), bucket="margin >= 0.5"),
        "all": dict(bucket(lambda margin: True), bucket="all"),
    }

    stale = [
        {
            "id": item["id"],
            "ts_utc": item["ts_utc"],
            "age_days": item["age_days"],
            "winner": item["winner"],
            "margin": item["margin"],
        }
        for item in decisions
        if item["confirmed"] is None
        and item["age_days"] is not None
        and item["age_days"] > stale_days
    ]
    stale.sort(key=lambda row: -(row["age_days"] or 0.0))

    resolved_count = sum(1 for item in decisions if item["confirmed"] is not None)
    return {
        "path": resolved_path,
        "stale_days": stale_days,
        "total_records": len(records),
        "total_decisions": len(decisions),
        "resolved_decisions": resolved_count,
        "unresolved_decisions": len(decisions) - resolved_count,
        "decisions": decisions,
        "calibration": calibration,
        "stale": stale,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_record(record: Mapping[str, Any]) -> None:
    if _kind(record) == "resolution":
        print(
            "Resolved %s / %s: %s (fired=%s) at %s"
            % (
                record.get("decision_id"),
                record.get("option_id"),
                record.get("outcome"),
                "true" if record.get("fired") else "false",
                record.get("ts_utc"),
            )
        )
    else:
        print(
            "Logged %s: winner=%s margin=%s at %s"
            % (record.get("id"), record.get("winner"), record.get("margin"), record.get("ts_utc"))
        )
    print("  sha256     %s" % record.get("sha256"))
    print("  prev_sha256 %s" % (record.get("prev_sha256") or "<first record>"))


def _print_stats(payload: Mapping[str, Any]) -> None:
    print("Ledger: %s" % payload["path"])
    print(
        "Decisions: %d (resolved %d, unresolved %d)"
        % (
            payload["total_decisions"],
            payload["resolved_decisions"],
            payload["unresolved_decisions"],
        )
    )
    for item in payload["decisions"]:
        print(
            "  %-32s winner=%-6s margin=%.3f status=%s"
            % (item["id"], item["winner"], item["margin"], item["status"])
        )
    print("")
    print("Calibration (winner confirmed after the outcome):")
    for key in ("thin", "wide", "all"):
        row = payload["calibration"][key]
        rate = row["confirm_rate"]
        print(
            "  %-4s %-16s n=%-3d confirmed=%-3d rejected=%-3d rate=%s"
            % (
                key,
                row["bucket"],
                row["decisions"],
                row["confirmed"],
                row["rejected"],
                "n/a" if rate is None else "%.3f" % rate,
            )
        )
    if payload["stale"]:
        print("")
        print("Unresolved for more than %d days:" % payload["stale_days"])
        for row in payload["stale"]:
            print("  %-32s age=%s days" % (row["id"], int(row["age_days"] or 0)))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gama_decision.ledger",
        description="Append-only, hash-chained decision ledger (log/resolve/stats/verify).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    log_cmd = sub.add_parser("log", help="append a decision record")
    log_cmd.add_argument("--input", required=True, help="decision file (.json/.yaml/.yml)")
    log_cmd.add_argument("--result", help="result JSON (default: run mcda.decide on --input)")
    log_cmd.add_argument("--note", default="")
    log_cmd.add_argument("--ledger", "--path", dest="ledger", default=None)
    log_cmd.add_argument("--json", action="store_true")

    resolve_cmd = sub.add_parser("resolve", help="append a resolution record")
    resolve_cmd.add_argument(
        "--input", help="resolution JSON {decision_id, option_id, outcome, evidence}"
    )
    resolve_cmd.add_argument("--decision-id")
    resolve_cmd.add_argument("--option")
    resolve_cmd.add_argument("--outcome", choices=list(OUTCOMES))
    resolve_cmd.add_argument("--evidence", default="")
    resolve_cmd.add_argument("--note", default="")
    resolve_cmd.add_argument("--ledger", "--path", dest="ledger", default=None)
    resolve_cmd.add_argument("--json", action="store_true")

    stats_cmd = sub.add_parser("stats", help="outcome status + calibration")
    stats_cmd.add_argument("--ledger", "--path", "--input", dest="ledger", default=None)
    stats_cmd.add_argument("--days", type=int, default=DEFAULT_STALE_DAYS)
    stats_cmd.add_argument("--json", action="store_true")

    verify_cmd = sub.add_parser("verify", help="verify the hash chain")
    verify_cmd.add_argument("--ledger", "--path", "--input", dest="ledger", default=None)
    verify_cmd.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    try:
        if args.command == "log":
            decision = load_decision(args.input)
            if args.result:
                with open(args.result, "r", encoding="utf-8") as handle:
                    result = json.load(handle)
            else:
                result = mcda_decide(decision)
            record = log(decision, result, path=args.ledger, note=args.note)
            if args.json:
                print(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True))
            else:
                _print_record(record)
            return 0

        if args.command == "resolve":
            payload: Dict[str, Any] = {}
            if args.input:
                with open(args.input, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            decision_id = args.decision_id or payload.get("decision_id") or payload.get("id")
            option_id = args.option or payload.get("option_id") or payload.get("option")
            outcome = args.outcome or payload.get("outcome")
            evidence = args.evidence or payload.get("evidence") or ""
            if not decision_id or not option_id or not outcome:
                raise LedgerError(
                    "resolve needs decision_id, option_id and outcome "
                    "(flags or --input JSON)"
                )
            record = resolve(
                decision_id,
                option_id,
                outcome,
                evidence=evidence,
                path=args.ledger,
                note=args.note,
            )
            if args.json:
                print(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True))
            else:
                _print_record(record)
            return 0

        if args.command == "stats":
            payload = stats(args.ledger, stale_days=args.days)
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
            else:
                _print_stats(payload)
            return 0

        ok, violation = verify_chain(args.ledger)
        if args.json:
            print(
                json.dumps(
                    {"ok": ok, "first_violation": violation},
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )
        elif ok:
            print("OK: hash chain intact (%s)" % _resolve_path(args.ledger))
        else:
            print(
                "BROKEN at line %s: %s (%s)"
                % (violation.get("line"), violation.get("reason"), _resolve_path(args.ledger))
            )
        return 0 if ok else 1
    except (LedgerError, OSError, TypeError, ValueError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print("ERROR: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
