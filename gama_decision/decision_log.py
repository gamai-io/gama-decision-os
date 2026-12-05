#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tamper-evident audit log for L0 decisions.

Every decision the runtime makes can be appended to a JSONL file that a
customer can hand to an auditor:

    {"ts":"2026-12-05T10:41:22.123Z","decision":"deny","tier":"IRREVERSIBLE",
     "rule_id":"rm-recursive","hash":"...","tool":"shell","latency_ms":0.07,
     "policy_version":null,"prev_hash":null}

Design goals:

  * **No raw arguments ever land on disk.** `log_decision()` copies a fixed
    whitelist of envelope fields; tool arguments are represented only by the
    caller-supplied SHA-256 (`args_hash`).
  * **Hash chain.** Each line carries `hash = sha256(canonical_json(entry
    without "hash"))` and `prev_hash` = hash of the previous line. Editing,
    inserting, deleting or re-ordering a line breaks verification.
  * **Rotation by size** (default 10 MB -> `<path>.1`), with the chain kept
    continuous across rotated segments.
  * **Thread-safe** within a process (a single lock per path), and uses POSIX
    `flock` for the append when available.

Standard library only, Python 3.9+.

Usage:
    from gama_decision.decision_log import DecisionLog, log_decision, verify_log
    env = decide_request("rm -rf /")
    log_decision(env, tool="shell", path="audit.jsonl")
    verify_log("audit.jsonl")   # {"ok": True, "entries": 1, "first_bad": None}
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

try:  # POSIX advisory locking; absent on Windows
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows only
    _fcntl = None

__all__ = [
    "DEFAULT_PATH",
    "ENV_PATH",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_BACKUPS",
    "DecisionLog",
    "canonical_json",
    "entry_hash",
    "log_decision",
    "replay_log",
    "verify_log",
    "read_entries",
]

DEFAULT_PATH = "decision_audit.jsonl"
ENV_PATH = "GAMA_DECISION_LOG"
DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
DEFAULT_BACKUPS = 3

# Ceiling for how much of the tail we re-read to recover the previous hash.
_TAIL_READ = 65536

# One lock per resolved absolute path, so two DecisionLog instances on the same
# file do not interleave their read-seal-append sequences.
_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

# Only these envelope keys are ever copied into the audit file. Deliberately
# excludes anything that could contain raw tool arguments (cmd/command/code/
# query/sql/filePath/prompt/...).
_SAFE_FIELDS = (
    "decision_id",
    "decision",
    "verdict",
    "tier",
    "risk",
    "risk_level",
    "confidence",
    "rule_id",
    "reason",
    "domain",
    "intent",
    "route",
    "latency_ms",
    "policy_version",
    "policy_hash",
    "bound_hash",
    "profile",
    "decision_source",
    "requires_escalation",
    "sandbox_recommended",
)


# ---------------------------------------------------------------------------
# Canonical JSON + hashing
# ---------------------------------------------------------------------------
def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, UTF-8 friendly."""
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def entry_hash(entry: Mapping[str, Any]) -> str:
    """Hash of an entry ignoring its own ``hash`` field."""
    body = {k: v for k, v in entry.items() if k != "hash"}
    return _sha256_text(canonical_json(body))


def _now_iso() -> str:
    dt = datetime.now(timezone.utc)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _resolve_path(path: Optional[Any] = None) -> str:
    if path is None:
        path = os.environ.get(ENV_PATH) or DEFAULT_PATH
    return os.path.expanduser(os.fspath(path))


def _lock_for(path: str) -> threading.Lock:
    key = os.path.abspath(path)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


# ---------------------------------------------------------------------------
# Low-level file helpers
# ---------------------------------------------------------------------------
def _read_tail_hash(path: str) -> Optional[str]:
    """Return the ``hash`` of the last non-empty line, or None."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size <= 0:
                return None
            handle.seek(max(0, size - _TAIL_READ))
            data = handle.read()
    except FileNotFoundError:
        return None
    text = data.decode("utf-8", "replace")
    for line in reversed(text.split("\n")):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            return None
        if isinstance(record, dict):
            value = record.get("hash")
            return value if isinstance(value, str) else None
        return None
    return None


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _rotate(path: str, backups: int) -> None:
    """path -> path.1, path.1 -> path.2, ... dropping path.<backups>."""
    oldest = "%s.%d" % (path, backups)
    if os.path.exists(oldest):
        try:
            os.remove(oldest)
        except OSError:
            pass
    for index in range(backups - 1, 0, -1):
        src = "%s.%d" % (path, index)
        dst = "%s.%d" % (path, index + 1)
        if os.path.exists(src):
            os.replace(src, dst)
    if os.path.exists(path):
        os.replace(path, "%s.1" % path)


def _append_line(path: str, line: str) -> None:
    with open(path, "ab") as handle:
        if _fcntl is not None:
            try:
                _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
            except OSError:  # pragma: no cover - exotic filesystems
                pass
        try:
            handle.write((line + "\n").encode("utf-8"))
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:  # pragma: no cover
                pass
        finally:
            if _fcntl is not None:
                try:
                    _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
                except OSError:  # pragma: no cover
                    pass


# ---------------------------------------------------------------------------
# DecisionLog
# ---------------------------------------------------------------------------
class DecisionLog:
    """Append-only, hash-chained, size-rotated JSONL audit log."""

    def __init__(
        self,
        path: Optional[Any] = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backups: int = DEFAULT_BACKUPS,
    ) -> None:
        self.path = _resolve_path(path)
        self.max_bytes = int(max_bytes) if max_bytes else DEFAULT_MAX_BYTES
        self.backups = max(1, int(backups))
        self._lock = _lock_for(self.path)
        self._last_hash: Optional[str] = _read_tail_hash(self.path)

    def write(self, entry: Mapping[str, Any]) -> Dict[str, Any]:
        """Seal ``entry`` against the chain tail and append it as one line."""
        if not isinstance(entry, Mapping):
            raise TypeError("entry must be a mapping")
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        with self._lock:
            prev = _read_tail_hash(self.path)
            size = _file_size(self.path)
            if size > 0 and size >= self.max_bytes:
                # Chain stays continuous: the rotated segment's tail hash is
                # the first ``prev_hash`` of the fresh segment.
                _rotate(self.path, self.backups)
            record = {k: v for k, v in entry.items() if k not in ("hash", "prev_hash")}
            record["prev_hash"] = prev
            record["hash"] = entry_hash(record)
            _append_line(self.path, canonical_json(record))
            self._last_hash = record["hash"]
            return record

    def read(self) -> List[Dict[str, Any]]:
        return read_entries(self.path)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def log_decision(
    env: Mapping[str, Any],
    tool: Optional[str] = None,
    args_hash: Optional[str] = None,
    path: Optional[Any] = None,
    policy_hash: Optional[str] = None,
    replay_input: Optional[str] = None,
    store_text: bool = False,
) -> Dict[str, Any]:
    """Persist one L0 envelope as an audit line and return the sealed entry.

    Only whitelisted, non-sensitive fields are copied. Raw tool arguments are
    never written: if you need to prove *which* arguments were used, pass
    ``args_hash = sha256(canonical_json(args))``.

    ``policy_hash`` (or ``env["policy_hash"]``) is recorded together with
    ``bound_hash = sha256(f"{decision_hash}:{policy_hash}")`` when both hashes
    are available, so a policy can be bound to an already published decision
    without touching ``decision_hash``.

    **Sensitive:** ``replay_input`` is the raw request text. Only its SHA-256 is
    stored by default (``store_text=False``). Set ``store_text=True`` to also
    write the plaintext ``text`` field; that makes the log replayable but the
    text is then readable by anyone who can read the JSONL file.
    """
    if not isinstance(env, Mapping):
        raise TypeError("env must be a mapping (DecisionEnvelope)")

    entry: Dict[str, Any] = {
        "ts": str(env.get("ts") or _now_iso()),
        "decision": str(env.get("decision") or env.get("verdict") or ""),
        "tier": env.get("tier"),
        "rule_id": env.get("rule_id"),
        "tool": tool if tool is not None else env.get("tool"),
        "latency_ms": env.get("latency_ms"),
        "policy_version": env.get("policy_version"),
    }
    # Extra non-sensitive envelope fields, when present.
    for key in _SAFE_FIELDS:
        if key in entry:
            continue
        if key in env and env[key] is not None:
            entry[key] = env[key]
    decision_hash = env.get("decision_hash")
    if decision_hash is not None:
        entry["decision_hash"] = str(decision_hash)
    if args_hash is not None:
        entry["args_sha256"] = str(args_hash)

    bound = policy_hash if policy_hash is not None else env.get("policy_hash")
    if bound is not None:
        entry["policy_hash"] = str(bound)
        existing = env.get("bound_hash")
        if existing is not None:
            entry["bound_hash"] = str(existing)
        elif entry.get("decision_hash"):
            entry["bound_hash"] = _sha256_text(
                "%s:%s" % (entry["decision_hash"], entry["policy_hash"])
            )

    if replay_input is not None:
        text = str(replay_input)
        entry["text_sha256"] = _sha256_text(text)
        if store_text:
            entry["text"] = text

    return DecisionLog(path).write(entry)


def _segments(path: str) -> List[str]:
    """Existing segments, oldest first: [.N, ..., .1, main]."""
    older: List[str] = []
    index = 1
    while os.path.exists("%s.%d" % (path, index)):
        older.append("%s.%d" % (path, index))
        index += 1
    older.reverse()
    segments = list(older)
    if os.path.exists(path) or not segments:
        segments.append(path)
    return segments


def _raw_records(path: str) -> List[Dict[str, Any]]:
    """Parse every line across segments without enforcing chain integrity.

    Replay must be able to *report* a tampered entry, so it cannot refuse to
    read a log whose chain no longer verifies; :func:`verify_log` is reported
    separately as ``chain_ok``.
    """
    records: List[Dict[str, Any]] = []
    for segment in _segments(path):
        try:
            with open(segment, "rb") as handle:
                data = handle.read()
        except FileNotFoundError:
            continue
        text = data.decode("utf-8", "replace")
        for number, line in enumerate(text.split("\n"), 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            records.append({"segment": segment, "line": number, "entry": entry})
    return records


def replay_log(
    path: Optional[Any] = None,
    policy: Optional[Any] = None,
) -> Dict[str, Any]:
    """Recompute logged decisions from stored request text and compare hashes.

    Only entries that carry the request text can be replayed: either the
    ``text`` field written with ``log_decision(..., store_text=True)`` or an
    explicit ``replay_input`` string field. Entries that only have
    ``args_sha256`` (or only ``text_sha256``) cannot be reconstructed and are
    counted as ``skipped``. ``policy`` may be a ``Policy`` or a path; when
    given, the logged ``policy_hash``/``bound_hash`` must match it.

    Report: ``{"checked", "diverged", "skipped", "first_divergence",
    "chain_ok", "entries"}``.
    """
    from .decision_l0 import decide_request

    current_policy_hash: Optional[str] = None
    if policy is not None:
        from .policy import load_policy

        if isinstance(policy, (str, os.PathLike)):
            policy = load_policy(policy)
        current_policy_hash = getattr(policy, "policy_hash", None)

    resolved = _resolve_path(path)
    records = _raw_records(resolved)
    chain = verify_log(resolved)

    checked = 0
    diverged = 0
    skipped = 0
    first: Optional[Dict[str, Any]] = None

    for record in records:
        entry = record["entry"]
        if not isinstance(entry, dict):
            skipped += 1
            continue

        text = entry.get("text")
        if not isinstance(text, str) or not text:
            candidate = entry.get("replay_input")
            text = candidate if isinstance(candidate, str) and candidate else None
        if not text:
            # No text was stored (the default): arguments are not recoverable.
            skipped += 1
            continue

        if entry.get("decision_source") == "tool_gate":
            # Tool-gate hashes cover arguments that are never stored, so text
            # cannot reproduce them; do not report a false divergence.
            skipped += 1
            continue

        checked += 1
        reasons: List[str] = []

        expected_text_hash = entry.get("text_sha256")
        if expected_text_hash and _sha256_text(text) != expected_text_hash:
            reasons.append("text_sha256")

        profile = str(entry.get("profile") or "general")
        try:
            fresh = decide_request(text, profile=profile)
        except Exception as exc:  # pragma: no cover - defensive
            fresh = {}
            reasons.append("replay_error:%s" % exc)

        stored_decision = str(entry.get("decision") or "")
        stored_hash = entry.get("decision_hash")
        if fresh:
            if stored_decision != str(fresh.get("decision") or ""):
                reasons.append("decision")
            if stored_hash and str(stored_hash) != str(fresh.get("decision_hash") or ""):
                reasons.append("decision_hash")

        if current_policy_hash is not None:
            if entry.get("policy_hash") != current_policy_hash:
                reasons.append("policy_hash")
            stored_bound = entry.get("bound_hash")
            if stored_bound and stored_hash:
                expected_bound = _sha256_text(
                    "%s:%s" % (stored_hash, current_policy_hash)
                )
                if stored_bound != expected_bound:
                    reasons.append("bound_hash")

        if reasons:
            diverged += 1
            if first is None:
                first = {
                    "segment": record["segment"],
                    "line": record["line"],
                    "reasons": reasons,
                    "expected_decision": stored_decision,
                    "replayed_decision": (fresh or {}).get("decision"),
                    "expected_decision_hash": stored_hash,
                    "replayed_decision_hash": (fresh or {}).get("decision_hash"),
                    "text_sha256": entry.get("text_sha256"),
                }

    return {
        "checked": checked,
        "diverged": diverged,
        "skipped": skipped,
        "first_divergence": first,
        "chain_ok": bool(chain.get("ok")),
        "entries": len(records),
    }


def verify_log(path: Optional[Any] = None) -> Dict[str, Any]:
    """Recompute every hash and chain link across rotated segments.

    Returns ``{"ok": bool, "entries": int, "first_bad": dict|None}`` plus the
    number of segments checked. The first line of the oldest segment anchors
    the chain (its ``prev_hash`` cannot be verified without an earlier file).
    """
    resolved = _resolve_path(path)
    segments = _segments(resolved)

    total = 0
    prev: Optional[str] = None
    anchor_seen = False
    for segment in segments:
        try:
            with open(segment, "rb") as handle:
                data = handle.read()
        except FileNotFoundError:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            line = data[: exc.start].count(b"\n") + 1
            return {
                "ok": False,
                "entries": total,
                "first_bad": {"file": segment, "line": line, "reason": "invalid_utf8"},
                "segments": len(segments),
            }
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        for number, line in enumerate(lines, 1):
            if not line.strip():
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "blank_line"},
                    "segments": len(segments),
                }
            try:
                record = json.loads(line)
            except ValueError:
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "invalid_json"},
                    "segments": len(segments),
                }
            if not isinstance(record, dict):
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "not_an_object"},
                    "segments": len(segments),
                }
            stored = record.get("hash")
            if not isinstance(stored, str) or not stored:
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "missing_hash"},
                    "segments": len(segments),
                }
            if entry_hash(record) != stored:
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "hash_mismatch"},
                    "segments": len(segments),
                }
            if not anchor_seen:
                # Oldest surviving line: accept its prev_hash as the anchor.
                prev = record.get("prev_hash")
                anchor_seen = True
            elif record.get("prev_hash") != prev:
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "chain_mismatch"},
                    "segments": len(segments),
                }
            # Reject any formatting edit too, since we always write canonical JSON.
            if canonical_json(record) != line:
                return {
                    "ok": False,
                    "entries": total,
                    "first_bad": {"file": segment, "line": number, "reason": "non_canonical_line"},
                    "segments": len(segments),
                }
            prev = stored
            total += 1

    return {"ok": True, "entries": total, "first_bad": None, "segments": len(segments)}


def read_entries(path: Optional[Any] = None) -> List[Dict[str, Any]]:
    """Read every entry across segments. Raises ValueError on a broken chain."""
    result = verify_log(path)
    if not result["ok"]:
        bad = result["first_bad"] or {}
        raise ValueError(
            "audit log is broken at %s line %s (%s)"
            % (bad.get("file"), bad.get("line"), bad.get("reason"))
        )
    entries: List[Dict[str, Any]] = []
    for segment in _segments(_resolve_path(path)):
        try:
            with open(segment, "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        entries.append(json.loads(line))
        except FileNotFoundError:
            continue
    return entries
