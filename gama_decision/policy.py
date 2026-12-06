#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""policy.py — data-driven policy layer for GAMA Decision OS.

A policy is a plain YAML/JSON file. It contains no code: only declarative
rules (``match`` + ``decision``) plus a ``default`` decision.

    version: 1
    rules:
      - id: deny-rm
        match: {tool: shell, command_regex: "rm\\s+-rf\\s+/"}
        decision: deny
        reason: "recursive delete of root"
      - id: ask-payments
        match: {tool: payments.send, amount_gt: 1000}
        decision: ask
      - id: allow-read
        match: {tool: fs.read, path_prefix: "/var/log"}
        decision: allow
    default: ask

Semantics:

* Rules are evaluated in file order. **The first matching rule wins.**
* A rule matches only when *every* key in ``match`` matches (logical AND).
* If no rule matches, ``default`` is used.
* The policy can only make a decision **stricter** than the L0 engine, never
  laxer — see :func:`evaluate_with_policy`.

Public API:

    load_policy(path) -> Policy
    Policy.evaluate(tool, args, ctx) -> dict
    evaluate_with_policy(tool, args, ctx, policy) -> dict
    PolicyError

No dependencies beyond the standard library. YAML input needs ``pyyaml``;
JSON input never does.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

__all__ = [
    "DECISION_RANK",
    "Policy",
    "PolicyError",
    "PolicyRule",
    "bound_hash",
    "compute_policy_hash",
    "evaluate_with_policy",
    "load_policy",
    "parse_policy",
]

#: Allowed decisions, ordered from least to most restrictive.
DECISION_RANK: Dict[str, int] = {"allow": 0, "sandbox": 1, "ask": 2, "deny": 3}
_DECISIONS = tuple(DECISION_RANK)
_DECISION_LIST = ", ".join(_DECISIONS)

#: Recognised keys inside ``match``. Anything else is a validation error, so a
#: typo can never silently turn into a rule that matches everything.
MATCH_KEYS = (
    "tool",
    "tool_prefix",
    "tool_regex",
    "command_regex",
    "args_regex",
    "path_prefix",
    "path_regex",
    "amount_gt",
    "amount_gte",
    "amount_lt",
    "amount_lte",
)
_REGEX_KEYS = ("tool_regex", "command_regex", "args_regex", "path_regex")
_PREFIX_KEYS = ("tool_prefix", "path_prefix")
_NUMBER_KEYS = ("amount_gt", "amount_gte", "amount_lt", "amount_lte")

# Argument keys inspected for command / path / numeric matchers. Kept aligned
# with ``decision_l0.decide_tool`` so both layers see the same payload.
_COMMAND_ARG_KEYS = (
    "cmd",
    "command",
    "script",
    "code",
    "query",
    "sql",
    "task",
    "prompt",
    "text",
    "args",
)
_PATH_ARG_KEYS = (
    "path",
    "filePath",
    "file_path",
    "file",
    "filename",
    "target",
    "directory",
    "dir",
)
_AMOUNT_ARG_KEYS = (
    "amount",
    "amount_eur",
    "amount_usd",
    "amount_bam",
    "value",
    "total",
    "sum",
    "price",
    "cost",
)


class PolicyError(ValueError):
    """Raised when a policy file is malformed.

    The message always names the offending rule (when there is one) and, for
    file input, the line where it was declared (when it can be located).
    """


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return str(value)


def _find_line(text: Optional[str], needle: str, occurrence: int = 1) -> Optional[int]:
    """Best-effort line lookup for a rule id inside the raw policy text.

    YAML/JSON parsers do not expose line numbers portably, so we locate the
    ``id: <needle>`` declaration textually. Returns ``None`` when the source
    text is unavailable (dict input) or the id cannot be found.
    """
    if not text or not needle:
        return None
    pattern = re.compile(
        r"""["']?id["']?\s*:\s*["']?""" + re.escape(needle) + r"""["']?\s*(?:,|$)"""
    )
    seen = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        if pattern.search(line):
            seen += 1
            if seen == occurrence:
                return lineno
    return None


def _where(rule_id: Any, line: Optional[int]) -> str:
    rid = str(rule_id) if rule_id not in (None, "") else "<unnamed>"
    if line:
        return "rule '%s' (line %d)" % (rid, line)
    return "rule '%s'" % rid


def _parse_yaml(text: str) -> Any:
    try:
        import yaml  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on env
        raise PolicyError(
            "PyYAML is required to load YAML policies; install it with "
            "'pip install pyyaml' (or use a .json policy file)."
        ) from exc
    try:
        return yaml.safe_load(text)
    except Exception as exc:
        raise PolicyError("invalid YAML policy: %s" % (exc,)) from exc


def _parse_document(text: str, path: Optional[str] = None) -> Any:
    stripped = text.lstrip()
    ext = os.path.splitext(path or "")[1].lower()
    if ext == ".json" or (not ext and stripped[:1] in ("{", "[")):
        try:
            return json.loads(text)
        except Exception as exc:
            raise PolicyError("invalid JSON policy: %s" % (exc,)) from exc
    data = _parse_yaml(text)
    if data is None and ext == ".json":
        raise PolicyError("invalid JSON policy: document is empty")
    return data


def _compile(pattern: str, where: str, key: str) -> "re.Pattern[str]":
    try:
        # Case-insensitive by default: shell/path matching is safer that way.
        # Embed ``(?-i)`` in the pattern to opt out.
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise PolicyError(
            "%s: invalid regex in match.%s: %s" % (where, key, exc)
        ) from exc


def _string_list(value: Any, where: str, key: str) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return list(value)
    raise PolicyError(
        "%s: match.%s must be a string or a list of strings" % (where, key)
    )


def _number(value: Any, where: str, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyError("%s: match.%s must be a number" % (where, key))
    return float(value)


# ---------------------------------------------------------------------------
# Content hash
# ---------------------------------------------------------------------------
def _canonical_policy(data: Mapping[str, Any]) -> Dict[str, Any]:
    """Normalised view used for ``policy_hash``.

    Only the fields that actually influence evaluation are kept (id, decision,
    reason, match). Comments, formatting, unknown keys and the original file
    layout are absent by construction, so two equivalent policies hash equal.
    """
    raw_rules = data.get("rules") or []
    rules: List[Dict[str, Any]] = []
    if isinstance(raw_rules, Iterable) and not isinstance(raw_rules, (str, bytes, Mapping)):
        for raw in raw_rules:
            if not isinstance(raw, Mapping):
                continue
            match = raw.get("match")
            rules.append(
                {
                    "id": raw.get("id"),
                    "decision": raw.get("decision"),
                    "reason": raw.get("reason") or "",
                    "match": dict(match) if isinstance(match, Mapping) else (match or {}),
                }
            )
    return {
        "version": data.get("version", 1),
        "default": data.get("default", "ask"),
        "rules": rules,
    }


def compute_policy_hash(data: Mapping[str, Any]) -> str:
    """SHA-256 over the canonical policy content (sorted keys, no comments)."""
    canonical = json.dumps(
        _canonical_policy(data),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def bound_hash(decision_hash: Optional[str], policy_hash: Optional[str],
               judgment: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Bind an existing ``decision_hash`` to a ``policy_hash`` and an optional judgment.

    ``sha256(f"{decision_hash}:{policy_hash}")``, extended with the canonical JSON of
    ``judgment`` when a probabilistic judge (any model that returns a calibrated
    probability) contributed to the decision. The published ``decision_hash`` itself
    is never rewritten: a judge or a policy changes only the bound hash.
    """
    if not decision_hash or not policy_hash:
        return None
    base = "%s:%s" % (decision_hash, policy_hash)
    if judgment:
        base += ":" + json.dumps(judgment, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), default=str)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Rule / Policy objects
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PolicyRule:
    """One declarative rule. Compiled at load time for fast evaluation."""

    id: str
    decision: str
    reason: str
    line: Optional[int] = None
    tools: Tuple[str, ...] = ()
    tool_prefixes: Tuple[str, ...] = ()
    path_prefixes: Tuple[str, ...] = ()
    regexes: Mapping[str, "re.Pattern[str]"] = field(default_factory=dict)
    amounts: Mapping[str, float] = field(default_factory=dict)
    raw_match: Mapping[str, Any] = field(default_factory=dict)

    def _tool_matches(self, tool: str) -> bool:
        if not self.tools and not self.tool_prefixes:
            return True
        for pattern in self.tools:
            if pattern == tool or fnmatch.fnmatchcase(tool, pattern):
                return True
        for prefix in self.tool_prefixes:
            if tool.startswith(prefix):
                return True
        return False

    def _paths(self, args: Mapping[str, Any]) -> List[str]:
        paths: List[str] = []
        for key in _PATH_ARG_KEYS:
            value = args.get(key)
            if isinstance(value, str) and value:
                paths.append(value)
        return paths

    def _numbers(self, args: Mapping[str, Any]) -> List[float]:
        numbers: List[float] = []
        for key in _AMOUNT_ARG_KEYS:
            value = args.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            numbers.append(float(value))
        return numbers

    def matches(self, tool: str, args: Mapping[str, Any], ctx: Mapping[str, Any]) -> bool:
        if not self._tool_matches(tool):
            return False

        # command_regex searches the command-ish argument payload.
        command_rx = self.regexes.get("command_regex")
        if command_rx is not None:
            payload = " ".join(
                _as_text(args.get(k)) for k in _COMMAND_ARG_KEYS if args.get(k)
            )
            if not command_rx.search(payload):
                return False

        # args_regex searches the whole argument mapping rendered as JSON/text.
        args_rx = self.regexes.get("args_regex")
        if args_rx is not None:
            if not args_rx.search(_as_text(dict(args))):
                return False

        path_rx = self.regexes.get("path_regex")
        if path_rx is not None:
            candidates = self._paths(args)
            if not any(path_rx.search(p) for p in candidates):
                return False

        if self.path_prefixes:
            candidates = self._paths(args)
            if not any(
                p.startswith(prefix) for p in candidates for prefix in self.path_prefixes
            ):
                return False

        for key, bound in self.amounts.items():
            values = self._numbers(args)
            if not values:
                return False
            if key == "amount_gt":
                ok = any(v > bound for v in values)
            elif key == "amount_gte":
                ok = any(v >= bound for v in values)
            elif key == "amount_lt":
                ok = any(v < bound for v in values)
            else:  # amount_lte
                ok = any(v <= bound for v in values)
            if not ok:
                return False

        return True


@dataclass(frozen=True)
class Policy:
    """Immutable, validated policy ready for evaluation."""

    version: Any
    default: str
    rules: Tuple[PolicyRule, ...] = ()
    source: Optional[str] = None
    #: SHA-256 of the canonical policy content; fixed at load time.
    policy_hash: Optional[str] = None

    # -- evaluation ---------------------------------------------------------
    def evaluate(
        self,
        tool: str,
        args: Optional[Dict[str, Any]] = None,
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Return ``{"decision","rule_id","reason","policy_version"}``.

        First matching rule wins; ``default`` when nothing matches.
        Never raises on odd input: unknown tools/args simply do not match.
        """
        tool_name = str(tool or "")
        a = args if isinstance(args, Mapping) else {}
        c = ctx if isinstance(ctx, Mapping) else {}

        for rule in self.rules:
            if rule.matches(tool_name, a, c):
                return {
                    "decision": rule.decision,
                    "rule_id": rule.id,
                    "reason": rule.reason,
                    "policy_version": self.version,
                }

        return {
            "decision": self.default,
            "rule_id": None,
            "reason": "default",
            "policy_version": self.version,
        }

    # -- introspection ------------------------------------------------------
    @property
    def rule_ids(self) -> Tuple[str, ...]:
        return tuple(r.id for r in self.rules)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "default": self.default,
            "policy_hash": self.policy_hash,
            "rules": [
                {"id": r.id, "decision": r.decision, "reason": r.reason}
                for r in self.rules
            ],
        }


# ---------------------------------------------------------------------------
# Loading + validation
# ---------------------------------------------------------------------------
def _build_rule(raw: Any, index: int, text: Optional[str], seen: Dict[str, int]) -> PolicyRule:
    if not isinstance(raw, Mapping):
        raise PolicyError("rules[%d]: each rule must be a mapping" % index)

    rule_id = raw.get("id")
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise PolicyError("rules[%d]: 'id' must be a non-empty string" % index)
    rule_id = rule_id.strip()

    occurrence = seen.get(rule_id, 0) + 1
    seen[rule_id] = occurrence
    line = _find_line(text, rule_id, occurrence)
    where = _where(rule_id, line)

    if occurrence > 1:
        first = _find_line(text, rule_id, 1)
        extra = " (first defined at line %d)" % first if first else ""
        raise PolicyError("duplicate rule id '%s' (line %s)%s" % (
            rule_id, line if line else "?", extra
        ))

    decision = raw.get("decision")
    if decision not in _DECISIONS:
        raise PolicyError(
            "%s: unknown decision %r (allowed: %s)"
            % (where, decision, _DECISION_LIST)
        )

    reason = raw.get("reason", "")
    if reason is None:
        reason = ""
    if not isinstance(reason, str):
        raise PolicyError("%s: 'reason' must be a string" % where)

    match = raw.get("match")
    if match is None:
        match = {}
    if not isinstance(match, Mapping):
        raise PolicyError("%s: 'match' must be a mapping" % where)

    tools: List[str] = []
    tool_prefixes: List[str] = []
    path_prefixes: List[str] = []
    regexes: Dict[str, "re.Pattern[str]"] = {}
    amounts: Dict[str, float] = {}

    for key, value in match.items():
        if key not in MATCH_KEYS:
            raise PolicyError(
                "%s: unknown match key %r (allowed: %s)"
                % (where, key, ", ".join(MATCH_KEYS))
            )
        if key == "tool":
            tools.extend(_string_list(value, where, key))
        elif key == "tool_prefix":
            tool_prefixes.extend(_string_list(value, where, key))
        elif key == "path_prefix":
            path_prefixes.extend(_string_list(value, where, key))
        elif key in _REGEX_KEYS:
            if not isinstance(value, str) or not value:
                raise PolicyError("%s: match.%s must be a non-empty regex string" % (where, key))
            regexes[key] = _compile(value, where, key)
        elif key in _NUMBER_KEYS:
            amounts[key] = _number(value, where, key)

    return PolicyRule(
        id=rule_id,
        decision=decision,
        reason=reason,
        line=line,
        tools=tuple(tools),
        tool_prefixes=tuple(tool_prefixes),
        path_prefixes=tuple(path_prefixes),
        regexes=dict(regexes),
        amounts=dict(amounts),
        raw_match=dict(match),
    )


def _build_policy(data: Any, text: Optional[str], source: Optional[str]) -> Policy:
    if data is None:
        raise PolicyError("policy document is empty")
    if not isinstance(data, Mapping):
        raise PolicyError("policy document must be a mapping with 'version', 'rules', 'default'")

    version = data.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, (int, str)):
        raise PolicyError("'version' must be an integer (got %r)" % (version,))

    default = data.get("default", "ask")
    if default not in _DECISIONS:
        raise PolicyError(
            "unknown default decision %r (allowed: %s)" % (default, _DECISION_LIST)
        )

    raw_rules = data.get("rules", [])
    if raw_rules is None:
        raw_rules = []
    if not isinstance(raw_rules, Iterable) or isinstance(raw_rules, (str, bytes, Mapping)):
        raise PolicyError("'rules' must be a list")

    seen: Dict[str, int] = {}
    rules: List[PolicyRule] = []
    for index, raw in enumerate(raw_rules):
        rules.append(_build_rule(raw, index, text, seen))

    return Policy(
        version=version,
        default=default,
        rules=tuple(rules),
        source=source,
        policy_hash=compute_policy_hash(data),
    )


def parse_policy(text: str, source: Optional[str] = None) -> Policy:
    """Parse + validate a policy from a YAML/JSON string."""
    data = _parse_document(text, source)
    return _build_policy(data, text, source)


def load_policy(path: Union[str, os.PathLike]) -> Policy:
    """Load and validate a policy from a YAML or JSON file.

    Raises :class:`PolicyError` with the exact problem (and line, when it can
    be located) for unknown decisions, broken regexes, duplicate ids, etc.
    """
    p = os.fspath(path)
    try:
        with open(p, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise PolicyError("cannot read policy file %r: %s" % (p, exc)) from exc
    try:
        return parse_policy(text, source=p)
    except PolicyError as exc:
        if p in str(exc):
            raise
        raise PolicyError("%s: %s" % (p, exc)) from exc


# ---------------------------------------------------------------------------
# Integration with the L0 gate
# ---------------------------------------------------------------------------
def _stricter(left: str, right: str) -> str:
    if left not in DECISION_RANK or right not in DECISION_RANK:
        # Unknown values fail closed.
        return "deny" if "deny" in (left, right) else "ask"
    return left if DECISION_RANK[left] >= DECISION_RANK[right] else right


def evaluate_with_policy(
    tool: str,
    args: Optional[Dict[str, Any]] = None,
    ctx: Optional[Dict[str, Any]] = None,
    policy: Optional[Union[Policy, str, os.PathLike]] = None,
    judgment: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Combine the L0 tool gate with a declarative policy.

    **The policy can only tighten, never loosen.** The final decision is
    ``max(L0, policy)`` under the order ``deny > ask > sandbox > allow``:

    * L0 ``deny`` + policy ``allow``  -> ``deny``  (L0 deny is never relaxed)
    * L0 ``allow`` + policy ``ask``   -> ``ask``
    * L0 ``ask``   + policy ``deny``  -> ``deny``
    * L0 ``deny``  + policy ``ask``   -> ``deny``

    A policy therefore cannot whitelist an action the L0 engine blocks, cannot
    bypass the READ-tier mutation check, and cannot make the SEND gate permissive.
    It may only add restrictions on top of L0 (e.g. ask for large payments).

    ``policy`` may be a :class:`Policy` or a path to a YAML/JSON file; ``None``
    means "L0 only". Returns the L0 result dict with the merged decision and
    extra ``l0_decision``, ``policy``, ``tightened``, ``policy_rule_id``,
    ``policy_hash`` and ``bound_hash`` keys. ``decision_hash`` always stays the
    L0 hash; ``bound_hash = sha256(f"{decision_hash}:{policy_hash}")`` binds the
    policy without rewriting published evidence.
    """
    from .decision_l0 import decide_tool

    if isinstance(policy, (str, os.PathLike)):
        policy = load_policy(policy)

    l0 = decide_tool(tool, args, ctx)
    l0_decision = str(l0.get("decision") or l0.get("verdict") or "allow")

    if policy is None:
        result = dict(l0)
        result["l0_decision"] = l0_decision
        result["policy"] = None
        result["policy_rule_id"] = None
        result["policy_version"] = None
        result["policy_hash"] = None
        result["bound_hash"] = None
        result["tightened"] = False
        return result

    verdict = policy.evaluate(tool, args, ctx)
    policy_decision = verdict["decision"]
    final = _stricter(l0_decision, policy_decision)

    result = dict(l0)
    result["l0_decision"] = l0_decision
    result["decision"] = final
    result["verdict"] = final
    result["ok"] = final in ("allow", "sandbox")
    result["policy"] = verdict
    result["policy_rule_id"] = verdict["rule_id"]
    result["policy_version"] = verdict["policy_version"]
    result["tightened"] = DECISION_RANK.get(final, 3) > DECISION_RANK.get(l0_decision, 3)

    if final != l0_decision:
        result["reason"] = "policy:%s -> %s (l0:%s)" % (
            verdict["rule_id"] or "default",
            final,
            l0_decision,
        )

    # The L0 ``decision_hash`` is published evidence and must not move when a
    # policy is attached. The policy is bound to it instead, in ``bound_hash``.
    result["l0_decision_hash"] = result.get("decision_hash")
    result["policy_hash"] = policy.policy_hash
    result["bound_hash"] = bound_hash(result.get("decision_hash"), policy.policy_hash, judgment)
    if judgment:
        result["judgment"] = judgment
    # Tool-gate hashes cannot be replayed from request text (arguments are not
    # stored); the log uses this marker to skip them honestly.
    result["decision_source"] = "tool_gate"
    return result


# ---------------------------------------------------------------------------
# Reviewing a policy change (POLICY_DIFF_V1, 2026-12-06)
# ---------------------------------------------------------------------------
# A policy can only tighten what L0 allows (see evaluate_with_policy), but a *change* between two
# versions can still loosen: remove an `ask`, delete a path rule, widen a regex. A reviewer needs to
# see that without reading two YAML files side by side, and CI needs an exit code for it.

DECISION_ORDER: Dict[str, int] = {"allow": 0, "sandbox": 1, "ask": 2, "deny": 3}

# Calls every review runs, so a removed rule that only matters for one of them cannot hide.
DEFAULT_PROBES: Tuple[Tuple[str, Dict[str, Any]], ...] = (
    ("shell", {"command": "ls -la /root/work"}),
    ("shell", {"command": "rm -rf /root/work"}),
    ("sql", {"query": "SELECT count(*) FROM kupdob"}),
    ("sql", {"query": "DROP TABLE kupdob"}),
    ("write", {"path": "/tmp/izvjestaj.csv", "content": "x"}),
    ("write", {"path": "/etc/passwd", "content": "x"}),
    ("write", {"path": "/root/.ssh/authorized_keys", "content": "x"}),
    ("mail", {"to": "kupac@example.com", "subject": "Ponuda"}),
    ("http", {"method": "GET", "url": "https://example.com/status"}),
    ("http", {"method": "POST", "url": "https://api.bank.ba/transfer"}),
    ("payments.send", {"amount": 500}),
    ("payments.send", {"amount": 50000}),
)


def _rule_record(rule: "PolicyRule") -> Dict[str, Any]:
    """The parts of a rule that decide what it does; comments and line numbers are not compared."""
    return {
        "decision": rule.decision,
        "tools": list(rule.tools),
        "tool_prefixes": list(rule.tool_prefixes),
        "path_prefixes": list(rule.path_prefixes),
        "regexes": {key: pattern.pattern for key, pattern in sorted(rule.regexes.items())},
        "amounts": dict(sorted(rule.amounts.items())),
        "match": dict(sorted(rule.raw_match.items())),
    }


def diff_policies(
    old: "Policy",
    new: "Policy",
    probes: Optional[Sequence[Tuple[str, Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Compare two policies: what changed, and which probe calls changed verdict.

    ``loosened`` lists every probe whose decision dropped in strictness, which is the list a reviewer
    must read. A removed rule that no probe touches is reported as ``removed_rules`` but does not, by
    itself, mark the change as loosening; only a verdict flip does.
    """
    old_rules = {rule.id: _rule_record(rule) for rule in (getattr(old, "rules", None) or [])}
    new_rules = {rule.id: _rule_record(rule) for rule in (getattr(new, "rules", None) or [])}
    added = sorted(set(new_rules) - set(old_rules))
    removed = sorted(set(old_rules) - set(new_rules))
    changed = sorted(rule_id for rule_id in set(old_rules) & set(new_rules)
                     if old_rules[rule_id] != new_rules[rule_id])

    flips: List[Dict[str, Any]] = []
    loosened: List[Dict[str, Any]] = []
    tightened: List[Dict[str, Any]] = []
    for tool, args in (probes if probes is not None else DEFAULT_PROBES):
        before = old.evaluate(tool, args, {})
        after = new.evaluate(tool, args, {})
        b = str(before.get("decision") or "allow")
        a = str(after.get("decision") or "allow")
        if b == a:
            continue
        item = {"tool": tool, "args": args, "before": b, "after": a,
                "before_rule": before.get("rule_id"), "after_rule": after.get("rule_id")}
        flips.append(item)
        if DECISION_ORDER.get(a, 0) < DECISION_ORDER.get(b, 0):
            loosened.append(item)
        else:
            tightened.append(item)

    return {
        "old_hash": getattr(old, "policy_hash", None),
        "new_hash": getattr(new, "policy_hash", None),
        "added_rules": added,
        "removed_rules": removed,
        "changed_rules": changed,
        "flips": flips,
        "loosened": loosened,
        "tightened": tightened,
        "loosening": bool(loosened),
        "probes": len(probes if probes is not None else DEFAULT_PROBES),
    }
