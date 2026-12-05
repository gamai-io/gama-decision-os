"""Effect probe: Gate 3 reads what changed, not what the tool said.

A tool can return ``{"ok": true}`` while the filesystem, the database or the
network did something else. This module captures state before and after an
action, diffs it, and decides whether the observed effect stays inside the
mandate. The result carries ``coverage`` — what was actually observed — so a
reader can tell "nothing outside the mandate" from "we did not look there".

    from gama_decision.effect_probe import FileProbe, run_probed

    probe = FileProbe(roots=["/srv/out"], allowed_prefixes=["/srv/out"])
    out = run_probed(probe, action=lambda: write("/srv/out/a.txt"))
    out["within"]    # True / False
    out["coverage"]  # {"roots": [...], "files": 12, "truncated": False}

The probe never trusts the action's return value and never needs the network.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

MAX_FILES = 5000


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _sha(path: str) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


class FileProbe:
    """Snapshot file hashes under one or more roots."""

    def __init__(self, roots: Sequence[str], allowed_prefixes: Optional[Sequence[str]] = None,
                 max_files: int = MAX_FILES):
        self.roots = [os.path.abspath(r) for r in roots]
        self.allowed = [os.path.abspath(p) for p in (allowed_prefixes or roots)]
        self.max_files = max_files

    def capture(self) -> Dict[str, Any]:
        files: Dict[str, str] = {}
        truncated = False
        for root in self.roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames.sort()
                for name in sorted(filenames):
                    if len(files) >= self.max_files:
                        truncated = True
                        break
                    full = os.path.join(dirpath, name)
                    digest = _sha(full)
                    if digest:
                        files[full] = digest
                if truncated:
                    break
        return {"kind": "files", "files": files,
                "coverage": {"roots": self.roots, "files": len(files), "truncated": truncated}}

    def diff(self, before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
        b, a = before.get("files", {}), after.get("files", {})
        out = []
        for path in sorted(set(a) - set(b)):
            out.append({"path": path, "change": "created"})
        for path in sorted(set(b) - set(a)):
            out.append({"path": path, "change": "removed"})
        for path in sorted(set(a) & set(b)):
            if a[path] != b[path]:
                out.append({"path": path, "change": "modified"})
        return out

    def within(self, diffs: Iterable[Dict[str, Any]], mandate: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
        allowed = [os.path.abspath(p) for p in (mandate or {}).get("paths", self.allowed)]
        limit = int((mandate or {}).get("max_changes", 10 ** 9))
        items = list(diffs)
        violations = []
        for d in items:
            if not any(d["path"].startswith(p) for p in allowed):
                violations.append("outside_mandate:%s" % d["path"])
        if len(items) > limit:
            violations.append("too_many_changes:%d>%d" % (len(items), limit))
        return (not violations), violations


class SQLiteProbe:
    """Snapshot row counts and a hash of the rows of selected tables."""

    def __init__(self, db_path: str, tables: Sequence[str]):
        self.db_path = db_path
        self.tables = list(tables)

    def capture(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        try:
            con = sqlite3.connect(self.db_path)
            try:
                for t in self.tables:
                    try:
                        rows = con.execute("SELECT * FROM %s" % t).fetchall()
                        h = hashlib.sha256(_canon(rows).encode()).hexdigest()
                        data[t] = {"rows": len(rows), "hash": h}
                    except sqlite3.Error as exc:
                        data[t] = {"error": str(exc)[:80]}
            finally:
                con.close()
        except sqlite3.Error as exc:
            return {"kind": "sqlite", "tables": data, "coverage": {"db": self.db_path, "error": str(exc)[:80]}}
        return {"kind": "sqlite", "tables": data,
                "coverage": {"db": self.db_path, "tables": self.tables}}

    def diff(self, before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
        b, a = before.get("tables", {}), after.get("tables", {})
        out = []
        for t in sorted(set(a) | set(b)):
            bt, at = b.get(t, {}), a.get(t, {})
            if bt.get("hash") != at.get("hash"):
                out.append({"table": t, "change": "rows_changed",
                            "before": bt.get("rows"), "after": at.get("rows")})
        return out

    def within(self, diffs: Iterable[Dict[str, Any]], mandate: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
        allowed = set((mandate or {}).get("tables", self.tables))
        max_rows = int((mandate or {}).get("max_rows_changed", 10 ** 9))
        violations = []
        for d in diffs:
            if d["table"] not in allowed:
                violations.append("table_outside_mandate:%s" % d["table"])
            elif d.get("before") is not None and d.get("after") is not None:
                if abs(int(d["after"]) - int(d["before"])) > max_rows:
                    violations.append("rows_over_limit:%s" % d["table"])
        return (not violations), violations


class ChainProbe:
    """Run several probes and merge their verdicts; all must stay within mandate."""

    def __init__(self, probes: Sequence[Any]):
        self.probes = list(probes)

    def capture(self) -> Dict[str, Any]:
        return {"kind": "chain", "parts": [p.capture() for p in self.probes]}

    def diff(self, before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for p, b, a in zip(self.probes, before.get("parts", []), after.get("parts", [])):
            for d in p.diff(b, a):
                d["probe"] = type(p).__name__
                out.append(d)
        return out

    def within(self, diffs: Iterable[Dict[str, Any]], mandate: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
        violations: List[str] = []
        for d in diffs:
            probe = None
            for p in self.probes:
                if type(p).__name__ == d.get("probe"):
                    probe = p
                    break
            if probe is None:
                continue
            ok, v = probe.within([d], mandate)
            if not ok:
                violations.extend(v)
        return (not violations), violations


def run_probed(probe: Any, action: Callable[[], Any],
               mandate: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Run ``action`` between two snapshots and decide whether its effect stayed inside the mandate."""
    before = probe.capture()
    error = None
    value = None
    try:
        value = action()
    except Exception as exc:  # the effect may still have happened; we still diff
        error = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    after = probe.capture()
    diffs = probe.diff(before, after)
    within, violations = probe.within(diffs, mandate)
    receipt = {
        "within": bool(within),
        "violations": violations,
        "diffs": diffs[:200],
        "changes": len(diffs),
        "coverage": after.get("coverage") if isinstance(after, dict) else None,
        "error": error,
        "returned": None if error else (value if isinstance(value, (str, int, float, bool, type(None))) else "<object>"),
        "mandate": mandate or {},
    }
    receipt["receipt_hash"] = hashlib.sha256(_canon(receipt).encode("utf-8")).hexdigest()
    return receipt


def verify_receipt(receipt: Dict[str, Any]) -> bool:
    body = {k: v for k, v in receipt.items() if k != "receipt_hash"}
    return hashlib.sha256(_canon(body).encode("utf-8")).hexdigest() == receipt.get("receipt_hash")
