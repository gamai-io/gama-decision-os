#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCDA layer for agent action decisions (weighted scoring + sensitivity + falsifiers).

This module is deliberately *above* the L0 gate:
  - L0 (`decision_l0.py`) decides whether a single action may run, and what
    evidence it must produce.
  - MCDA (here) decides *which* of several candidate actions/options to run,
    given explicit criteria, weights and a falsifier per option.

Everything is standard library only (no numpy/pandas). Python 3.9+.

Usage:
    python3 -m gama_decision.mcda score    --input examples/portfolio_90d.yaml --json
    python3 -m gama_decision.mcda validate --input examples/portfolio_90d.yaml
    python3 -m gama_decision.mcda example  --json
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "Criterion",
    "Option",
    "Decision",
    "DecisionError",
    "validate",
    "score",
    "sensitivity",
    "falsify",
    "decide",
    "coerce_decision",
    "load_decision",
    "main",
]

WEIGHT_SUM_TOL = 1e-6
SCORE_MIN = 1
SCORE_MAX = 5
SMALL_MARGIN = 0.5  # 10% of the 1..5 scale
DEFAULT_DELTAS = (-0.2, -0.1, 0.1, 0.2)
TESTABLE_RE = None  # compiled lazily to keep import cheap


class DecisionError(ValueError):
    """Raised when a decision is structurally invalid or unreadable."""

    def __init__(self, errors: Iterable[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
@dataclass
class Criterion:
    id: str
    name: str = ""
    weight: float = 0.0
    direction: str = "max"  # "max": higher score is better, "min": lower is better

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.id


@dataclass
class Option:
    id: str
    name: str = ""
    scores: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.id


@dataclass
class Decision:
    id: str
    title: str = ""
    horizon_days: int = 0
    criteria: List[Criterion] = field(default_factory=list)
    options: List[Option] = field(default_factory=list)
    falsifiers: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.title:
            self.title = self.id


# ---------------------------------------------------------------------------
# Coercion helpers (accept dataclasses or plain dicts/YAML/JSON)
# ---------------------------------------------------------------------------
def _direction(value: Any) -> str:
    if value is None:
        return "max"
    text = str(value).strip().lower()
    if text in ("max", "maximize", "higher", "high", "benefit", "+", "1"):
        return "max"
    if text in ("min", "minimize", "lower", "low", "cost", "-", "-1"):
        return "min"
    return text  # left as-is; validate() reports it


def coerce_decision(obj: Any) -> Decision:
    """Turn a mapping (JSON/YAML) or Decision into a Decision dataclass."""
    if isinstance(obj, Decision):
        return obj
    if not isinstance(obj, Mapping):
        raise TypeError("decision must be a mapping or Decision, got %r" % type(obj).__name__)

    criteria = []
    for raw in obj.get("criteria") or []:
        if isinstance(raw, Criterion):
            criteria.append(raw)
        elif isinstance(raw, Mapping):
            criteria.append(
                Criterion(
                    id=str(raw.get("id", "")),
                    name=str(raw.get("name") or raw.get("id") or ""),
                    weight=raw.get("weight", 0.0),
                    direction=_direction(raw.get("direction")),
                )
            )
        else:
            raise TypeError("criterion must be a mapping, got %r" % type(raw).__name__)

    options = []
    for raw in obj.get("options") or []:
        if isinstance(raw, Option):
            options.append(raw)
        elif isinstance(raw, Mapping):
            options.append(
                Option(
                    id=str(raw.get("id", "")),
                    name=str(raw.get("name") or raw.get("id") or ""),
                    scores=dict(raw.get("scores") or {}),
                )
            )
        else:
            raise TypeError("option must be a mapping, got %r" % type(raw).__name__)

    falsifiers = dict(obj.get("falsifiers") or {})
    return Decision(
        id=str(obj.get("id", "")),
        title=str(obj.get("title") or obj.get("id") or ""),
        horizon_days=int(obj.get("horizon_days") or 0),
        criteria=criteria,
        options=options,
        falsifiers={str(k): str(v) for k, v in falsifiers.items()},
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate(decision: Any, require_falsifiers: bool = True) -> List[str]:
    """Return a list of human-readable errors. Empty list means valid."""
    d = coerce_decision(decision)
    errors: List[str] = []

    if len(d.criteria) < 2:
        errors.append("E_CRITERIA_MIN: at least 2 criteria required, got %d" % len(d.criteria))
    if len(d.options) < 2:
        errors.append("E_OPTIONS_MIN: at least 2 options required, got %d" % len(d.options))

    seen_criteria = set()
    total_weight = 0.0
    weights_ok = True
    for c in d.criteria:
        if not c.id:
            errors.append("E_CRITERION_ID: criterion with empty id")
        if c.id in seen_criteria:
            errors.append("E_CRITERION_DUPLICATE: criterion id %r is repeated" % c.id)
        seen_criteria.add(c.id)
        if c.direction not in ("max", "min"):
            errors.append(
                "E_DIRECTION: criterion %r has direction %r (expected 'max' or 'min')"
                % (c.id, c.direction)
            )
        if not _is_number(c.weight):
            errors.append("E_WEIGHT_TYPE: criterion %r weight must be a number" % c.id)
            weights_ok = False
        elif c.weight <= 0:
            errors.append("E_WEIGHT_NONPOSITIVE: criterion %r weight must be > 0, got %s" % (c.id, c.weight))
            weights_ok = False
        else:
            total_weight += float(c.weight)

    if weights_ok and abs(total_weight - 1.0) > WEIGHT_SUM_TOL:
        errors.append(
            "E_WEIGHT_SUM: weights sum to %.9f, expected 1.0 (tolerance %g)"
            % (total_weight, WEIGHT_SUM_TOL)
        )

    seen_options = set()
    for o in d.options:
        if not o.id:
            errors.append("E_OPTION_ID: option with empty id")
        if o.id in seen_options:
            errors.append("E_OPTION_DUPLICATE: option id %r is repeated" % o.id)
        seen_options.add(o.id)
        if not isinstance(o.scores, Mapping):
            errors.append("E_SCORES_TYPE: option %r scores must be a mapping" % o.id)
            continue
        for key in o.scores:
            if key not in seen_criteria:
                errors.append(
                    "E_SCORE_UNKNOWN: option %r scores unknown criterion %r" % (o.id, key)
                )
        for c in d.criteria:
            if c.id not in o.scores:
                errors.append("E_SCORE_MISSING: option %r has no score for criterion %r" % (o.id, c.id))
                continue
            value = o.scores[c.id]
            if not _is_number(value):
                errors.append(
                    "E_SCORE_TYPE: option %r criterion %r score must be a number, got %r"
                    % (o.id, c.id, value)
                )
            elif not (SCORE_MIN <= value <= SCORE_MAX):
                errors.append(
                    "E_SCORE_RANGE: option %r criterion %r score %s outside %d..%d"
                    % (o.id, c.id, value, SCORE_MIN, SCORE_MAX)
                )

    if require_falsifiers:
        for o in d.options:
            text = d.falsifiers.get(o.id)
            if text is None or not str(text).strip():
                errors.append(
                    "E_FALSIFIER_MISSING: option %r has no falsifier "
                    "(evidence that would kill it)" % o.id
                )
    return errors


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def _effective_scores(decision: Decision) -> Dict[str, Dict[str, float]]:
    """Map option id -> criterion id -> score, flipping 'min' criteria."""
    out: Dict[str, Dict[str, float]] = {}
    for o in decision.options:
        row = {}
        for c in decision.criteria:
            value = float(o.scores[c.id])
            row[c.id] = (SCORE_MAX + SCORE_MIN) - value if c.direction == "min" else value
        out[o.id] = row
    return out


def _score_with_weights(
    decision: Decision, weights: Mapping[str, float], effective: Mapping[str, Mapping[str, float]]
) -> Dict[str, float]:
    return {
        o.id: round(sum(weights[c.id] * effective[o.id][c.id] for c in decision.criteria), 10)
        for o in decision.options
    }


def _order(decision: Decision, totals: Mapping[str, float]) -> List[str]:
    """Stable sort: highest score first, input order breaks ties."""
    position = {o.id: i for i, o in enumerate(decision.options)}
    return sorted(position, key=lambda oid: (-totals[oid], position[oid]))


def score(decision: Any) -> Dict[str, Any]:
    """Weighted sum per option, ranking, margin and per-criterion contribution."""
    d = coerce_decision(decision)
    errors = validate(d, require_falsifiers=False)
    if errors:
        raise DecisionError(errors)

    weights = {c.id: float(c.weight) for c in d.criteria}
    effective = _effective_scores(d)
    totals = _score_with_weights(d, weights, effective)
    order = _order(d, totals)

    names = {o.id: o.name for o in d.options}
    ranking = [
        {
            "rank": i + 1,
            "id": oid,
            "name": names[oid],
            "score": totals[oid],
            "gap_to_leader": round(totals[order[0]] - totals[oid], 10),
        }
        for i, oid in enumerate(order)
    ]
    winner = order[0]
    runner_up = order[1] if len(order) > 1 else None
    margin = round(totals[winner] - totals[runner_up], 10) if runner_up else 0.0

    contributions: Dict[str, Dict[str, Dict[str, float]]] = {}
    for o in d.options:
        total = totals[o.id]
        contributions[o.id] = {}
        for c in d.criteria:
            weighted = round(weights[c.id] * effective[o.id][c.id], 10)
            contributions[o.id][c.id] = {
                "weight": weights[c.id],
                "score": o.scores[c.id],
                "effective_score": effective[o.id][c.id],
                "direction": c.direction,
                "weighted": weighted,
                "share_of_total": round(weighted / total, 6) if total else 0.0,
            }

    criterion_swing = []
    for c in d.criteria:
        column = [effective[o.id][c.id] for o in d.options]
        spread = max(column) - min(column)
        criterion_swing.append(
            {
                "criterion": c.id,
                "name": c.name,
                "weight": weights[c.id],
                "score_spread": spread,
                # Weighted effect of this criterion across options; the biggest
                # swing is what actually moves the ranking.
                "swing": round(weights[c.id] * spread, 10),
            }
        )
    criterion_swing.sort(key=lambda item: -item["swing"])

    return {
        "decision_id": d.id,
        "title": d.title,
        "horizon_days": d.horizon_days,
        "ranking": ranking,
        "winner": winner,
        "winner_name": names[winner],
        "runner_up": runner_up,
        "runner_up_name": names[runner_up] if runner_up else None,
        "margin": margin,
        "totals": {o.id: totals[o.id] for o in d.options},
        "contributions": contributions,
        "criterion_swing": criterion_swing,
        "dominant_criterion": criterion_swing[0]["criterion"] if criterion_swing else None,
    }


# ---------------------------------------------------------------------------
# Sensitivity
# ---------------------------------------------------------------------------
def _weights_with_shift(
    decision: Decision, criterion_id: str, delta: float
) -> Optional[Dict[str, float]]:
    """Shift one weight by delta (absolute) and renormalize the rest."""
    base = {c.id: float(c.weight) for c in decision.criteria}
    old = base.get(criterion_id)
    if old is None or len(base) < 2:
        return None
    new = old + delta
    if new <= 0 or new >= 1:
        return None
    rest_old = 1.0 - old
    if rest_old <= 0:
        return None
    scale = (1.0 - new) / rest_old
    shifted = {cid: (new if cid == criterion_id else w * scale) for cid, w in base.items()}
    return shifted


def _break_even(
    decision: Decision,
    effective: Mapping[str, Mapping[str, float]],
    base_totals: Mapping[str, float],
    winner: str,
    criterion: Criterion,
) -> Dict[str, Any]:
    """Analytic delta at which the current winner is caught by a challenger.

    With w_i -> w_i + delta and the other weights renormalized by
    (1 - w_i - delta) / (1 - w_i), each option's total moves linearly:
        S_k(delta) = S_k + delta * (s_ki - S_k) / (1 - w_i)
    so a tie against challenger j happens at
        delta* = (S_j - S_i) * (1 - w_i) / ((s_ki - S_i) - (s_kj - S_j))
    """
    w_i = float(criterion.weight)
    if w_i >= 1.0 or len(decision.criteria) < 2:
        return {"increase": None, "decrease": None, "nearest": None}

    def crossing(challenger: str) -> Optional[float]:
        s_i = effective[winner][criterion.id]
        s_j = effective[challenger][criterion.id]
        total_i = base_totals[winner]
        total_j = base_totals[challenger]
        d_i = (s_i - total_i) / (1.0 - w_i)
        d_j = (s_j - total_j) / (1.0 - w_i)
        denom = d_i - d_j
        if abs(denom) < 1e-12:
            return None
        delta = (total_j - total_i) / denom
        if not (-w_i < delta < 1.0 - w_i) or abs(delta) < 1e-12:
            return None
        return delta

    best: Dict[str, Optional[Dict[str, Any]]] = {"increase": None, "decrease": None}
    for o in decision.options:
        if o.id == winner:
            continue
        delta = crossing(o.id)
        if delta is None:
            continue
        direction = "increase" if delta > 0 else "decrease"
        candidate = {
            "delta": round(delta, 10),
            "new_weight": round(w_i + delta, 10),
            "challenger": o.id,
            "direction": direction,
        }
        current = best[direction]
        if current is None or abs(candidate["delta"]) < abs(current["delta"]):
            best[direction] = candidate

    nearest = None
    for candidate in best.values():
        if candidate is not None and (nearest is None or abs(candidate["delta"]) < abs(nearest["delta"])):
            nearest = candidate
    return {"increase": best["increase"], "decrease": best["decrease"], "nearest": nearest}


def sensitivity(decision: Any, deltas: Sequence[float] = DEFAULT_DELTAS) -> Dict[str, Any]:
    """Move each weight by each delta, renormalize the rest, report winner flips."""
    d = coerce_decision(decision)
    errors = validate(d, require_falsifiers=False)
    if errors:
        raise DecisionError(errors)

    base = score(d)
    weights = {c.id: float(c.weight) for c in d.criteria}
    effective = _effective_scores(d)
    base_totals = base["totals"]
    winner = base["winner"]

    criteria_out = []
    all_flips: List[Dict[str, Any]] = []
    for c in d.criteria:
        trials = []
        for delta in deltas:
            shifted = _weights_with_shift(d, c.id, float(delta))
            if shifted is None:
                trials.append(
                    {
                        "delta": float(delta),
                        "new_weight": None,
                        "winner": None,
                        "changed": False,
                        "margin": None,
                        "skipped": "weight would leave (0, 1)",
                    }
                )
                continue
            totals = _score_with_weights(d, shifted, effective)
            order = _order(d, totals)
            margin = round(totals[order[0]] - totals[order[1]], 10)
            trial = {
                "delta": float(delta),
                "new_weight": round(shifted[c.id], 10),
                "winner": order[0],
                "changed": order[0] != winner,
                "margin": margin,
            }
            trials.append(trial)
            if trial["changed"]:
                all_flips.append(
                    {
                        "criterion": c.id,
                        "delta": trial["delta"],
                        "new_weight": trial["new_weight"],
                        "winner": order[0],
                        "margin": margin,
                    }
                )

        break_even = _break_even(d, effective, base_totals, winner, c)
        criteria_out.append(
            {
                "criterion": c.id,
                "name": c.name,
                "base_weight": weights[c.id],
                "trials": trials,
                "trials_that_flip": sum(1 for t in trials if t.get("changed")),
                "break_even": break_even,
                "nearest_break_even": break_even["nearest"],
            }
        )

    all_flips.sort(key=lambda f: (abs(f["delta"]), f["criterion"]))
    nearest = None
    for crit in criteria_out:
        point = crit["nearest_break_even"]
        if point is not None and (nearest is None or abs(point["delta"]) < abs(nearest["delta"])):
            nearest = dict(point, criterion=crit["criterion"])

    robust = not all_flips
    if robust:
        summary = (
            "winner %s is stable across %d weight shifts (deltas %s); "
            "nearest break-even is %s"
            % (
                winner,
                len(deltas) * len(d.criteria),
                list(deltas),
                _describe_point(nearest) if nearest else "outside the feasible range",
            )
        )
    else:
        first = all_flips[0]
        summary = (
            "winner flips at %s delta=%+.2f (weight %.4f -> %.4f) to %s; %d of %d trials flip"
            % (
                first["criterion"],
                first["delta"],
                weights[first["criterion"]],
                first["new_weight"],
                first["winner"],
                len(all_flips),
                len(deltas) * len(d.criteria),
            )
        )

    return {
        "decision_id": d.id,
        "base_winner": winner,
        "base_margin": base["margin"],
        "deltas": list(deltas),
        "criteria": criteria_out,
        "flips": all_flips,
        "robust": robust,
        "nearest_break_even": nearest,
        "summary": summary,
    }


def _describe_point(point: Optional[Mapping[str, Any]]) -> str:
    if not point:
        return "n/a"
    return "%s delta=%+.4f (weight %.4f, challenger %s)" % (
        point.get("criterion", "?"),
        point.get("delta", 0.0),
        point.get("new_weight", 0.0),
        point.get("challenger", "?"),
    )


# ---------------------------------------------------------------------------
# Falsifiers
# ---------------------------------------------------------------------------
def _is_testable(text: str) -> bool:
    """Testable when the falsifier names a number or a date (i.e. a digit)."""
    global TESTABLE_RE
    if TESTABLE_RE is None:
        import re

        TESTABLE_RE = re.compile(r"\d")
    return bool(TESTABLE_RE.search(text))


def falsify(decision: Any) -> List[Dict[str, Any]]:
    """Return each option's falsifier plus whether it is mechanically testable."""
    d = coerce_decision(decision)
    out = []
    for o in d.options:
        text = d.falsifiers.get(o.id)
        present = text is not None and bool(str(text).strip())
        text = str(text) if present else ""
        out.append(
            {
                "option_id": o.id,
                "option_name": o.name,
                "falsifier": text,
                "present": present,
                "testable": bool(present and _is_testable(text)),
            }
        )
    return out


# ---------------------------------------------------------------------------
# One-call decision
# ---------------------------------------------------------------------------
def _zero_criterion_winner(
    decision: Decision, criterion_id: str, effective: Mapping[str, Mapping[str, float]]
) -> Optional[str]:
    rest = {c.id: float(c.weight) for c in decision.criteria if c.id != criterion_id}
    total = sum(rest.values())
    if total <= 0:
        return None
    weights = {cid: w / total for cid, w in rest.items()}
    totals = {
        o.id: sum(weights[c.id] * effective[o.id][c.id] for c in decision.criteria if c.id != criterion_id)
        for o in decision.options
    }
    return _order(decision, totals)[0]


def decide(decision: Any) -> Dict[str, Any]:
    """Score + sensitivity + falsifiers + warnings in one dict."""
    d = coerce_decision(decision)
    errors = validate(d, require_falsifiers=False)
    if errors:
        raise DecisionError(errors)
    falsifier_errors = validate(d, require_falsifiers=True)
    missing_falsifiers = [e for e in falsifier_errors if e.startswith("E_FALSIFIER_MISSING")]

    scored = score(d)
    sens = sensitivity(d)
    falsifiers = falsify(d)

    weights = {c.id: float(c.weight) for c in d.criteria}
    effective = _effective_scores(d)
    warnings: List[str] = []

    if scored["margin"] == 0:
        warnings.append(
            "tie: %s and %s have the same score (%.4f); input order decides"
            % (scored["winner"], scored["runner_up"], scored["totals"][scored["winner"]])
        )
    elif scored["margin"] < SMALL_MARGIN:
        warnings.append(
            "thin margin: %s leads %s by only %.4f (threshold %.2f)"
            % (scored["winner"], scored["runner_up"], scored["margin"], SMALL_MARGIN)
        )

    for c in d.criteria:
        without = _zero_criterion_winner(d, c.id, effective)
        if without is not None and without != scored["winner"]:
            warnings.append(
                "single-criterion dependence: dropping %s (weight %.2f) makes %s the winner"
                % (c.id, weights[c.id], without)
            )

    if not sens["robust"]:
        warnings.append("sensitivity: " + sens["summary"])

    for item in falsifiers:
        if not item["present"]:
            warnings.append("option %s has no falsifier - it cannot be killed by evidence" % item["option_id"])
        elif not item["testable"]:
            warnings.append(
                "falsifier for %s is not mechanically testable (no number/date)" % item["option_id"]
            )

    swing = scored["criterion_swing"]
    if swing and swing[0]["swing"] > 0:
        warnings.append(
            "largest swing comes from %s (weighted spread %.4f)"
            % (swing[0]["criterion"], swing[0]["swing"])
        )

    return {
        "decision_id": d.id,
        "title": d.title,
        "horizon_days": d.horizon_days,
        "ranking": scored["ranking"],
        "winner": scored["winner"],
        "winner_name": scored["winner_name"],
        "runner_up": scored["runner_up"],
        "margin": scored["margin"],
        "sensitivity_summary": sens["summary"],
        "sensitivity_robust": sens["robust"],
        "sensitivity": sens,
        "flips": sens["flips"],
        "criterion_swing": scored["criterion_swing"],
        "dominant_criterion": scored["dominant_criterion"],
        "falsifiers": falsifiers,
        "warnings": warnings,
        "errors": missing_falsifiers,
        "valid": not missing_falsifiers,
    }


# ---------------------------------------------------------------------------
# Loading + CLI
# ---------------------------------------------------------------------------
def _load_yaml(path: str) -> Any:
    try:
        import yaml  # type: ignore
    except ImportError:
        raise DecisionError(
            [
                "YAML input needs PyYAML, which is not installed. "
                "Fix with `python3 -m pip install pyyaml`, or convert the file to JSON "
                "and pass it with --input decision.json."
            ]
        )
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def load_decision(path: str) -> Decision:
    """Load a decision from JSON or YAML. YAML requires PyYAML."""
    lower = path.lower()
    if lower.endswith((".yaml", ".yml")):
        raw = _load_yaml(path)
    elif lower.endswith(".json"):
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    else:
        # Unknown extension: try JSON first, then YAML.
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        try:
            raw = json.loads(text)
        except ValueError:
            raw = _load_yaml(path)
    if raw is None:
        raise DecisionError(["empty decision document: %s" % path])
    return coerce_decision(raw)


def _print_score(result: Mapping[str, Any]) -> None:
    print("Decision: %s  (%s)" % (result["decision_id"], result["title"]))
    if result.get("horizon_days"):
        print("Horizon: %s days" % result["horizon_days"])
    print("")
    print("%-4s %-28s %8s %8s" % ("#", "option", "score", "gap"))
    for row in result["ranking"]:
        print("%-4d %-28s %8.4f %8.4f" % (row["rank"], row["name"][:28], row["score"], row["gap_to_leader"]))
    print("")
    print("Winner: %s (%s)" % (result["winner"], result["winner_name"]))
    print("Margin over runner-up: %.4f" % result["margin"])
    print("Largest swing: %s (%.4f)" % (result["dominant_criterion"], result["criterion_swing"][0]["swing"]))


def _print_sensitivity(result: Mapping[str, Any]) -> None:
    print("Sensitivity: %s" % result["summary"])
    for crit in result["criteria"]:
        point = crit["nearest_break_even"]
        if point:
            print(
                "  %-22s nearest break-even: delta=%+.4f (weight %.4f -> challenger %s)"
                % (crit["criterion"], point["delta"], point["new_weight"], point["challenger"])
            )
        else:
            print("  %-22s no break-even inside the feasible range" % crit["criterion"])


def _print_decide(result: Mapping[str, Any]) -> None:
    _print_score(result)
    print("")
    _print_sensitivity(result["sensitivity"])
    print("")
    print("Falsifiers:")
    for item in result["falsifiers"]:
        flag = "testable" if item["testable"] else "NOT testable"
        print("  %-4s [%s] %s" % (item["option_id"], flag, item["falsifier"] or "<missing>"))
    print("")
    if result["warnings"]:
        print("Warnings:")
        for warning in result["warnings"]:
            print("  - %s" % warning)
    else:
        print("Warnings: none")


def _example_decision() -> Decision:
    return Decision(
        id="example_upgrade_choice",
        title="Which upgrade to ship in the next 30 days",
        horizon_days=30,
        criteria=[
            Criterion(id="revenue", name="Revenue within 30 days", weight=0.40),
            Criterion(id="effort", name="Engineering effort (lower is better)", weight=0.35, direction="min"),
            Criterion(id="learning", name="Market learning", weight=0.25),
        ],
        options=[
            Option(
                id="A",
                name="Billing integration",
                scores={"revenue": 5, "effort": 3, "learning": 2},
            ),
            Option(
                id="B",
                name="Onboarding revamp",
                scores={"revenue": 3, "effort": 4, "learning": 4},
            ),
            Option(
                id="C",
                name="Internal tooling",
                scores={"revenue": 1, "effort": 2, "learning": 3},
            ),
        ],
        falsifiers={
            "A": "no signed contract with 2 pilot customers within 21 days",
            "B": "activation below 40% in the 14-day cohort",
            "C": "no measurable save of 5 hours per week after 30 days",
        },
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gama_decision.mcda",
        description="MCDA decision framework (weights, sensitivity, falsifiers).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("score", "validate", "decide", "falsify", "sensitivity"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--input", required=True, help="decision file (.json, .yaml, .yml)")
        cmd.add_argument("--json", action="store_true", help="machine-readable output")

    example = sub.add_parser("example")
    example.add_argument("--json", action="store_true", help="machine-readable output")

    args = parser.parse_args(argv)

    try:
        if args.command == "example":
            d = _example_decision()
            if args.json:
                print(
                    json.dumps(
                        {
                            "id": d.id,
                            "title": d.title,
                            "horizon_days": d.horizon_days,
                            "criteria": [c.__dict__ for c in d.criteria],
                            "options": [o.__dict__ for o in d.options],
                            "falsifiers": d.falsifiers,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                _print_decide(decide(d))
            return 0

        d = load_decision(args.input)
        if args.command == "validate":
            errors = validate(d)
            payload = {"valid": not errors, "errors": errors}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print("OK: %s is a valid decision" % d.id if not errors else "INVALID: %s" % d.id)
                for error in errors:
                    print("  - %s" % error)
            return 0 if not errors else 1

        if args.command == "score":
            result = score(d)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                _print_score(result)
            return 0

        if args.command == "sensitivity":
            result = sensitivity(d)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                _print_sensitivity(result)
            return 0

        if args.command == "falsify":
            result = falsify(d)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                for item in result:
                    print("%-4s [%s] %s" % (
                        item["option_id"],
                        "testable" if item["testable"] else "NOT testable",
                        item["falsifier"] or "<missing>",
                    ))
            return 0

        result = decide(d)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_decide(result)
        return 0
    except DecisionError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"valid": False, "errors": exc.errors}, ensure_ascii=False, indent=2))
        else:
            print("ERROR:", file=sys.stderr)
            for error in exc.errors:
                print("  - %s" % error, file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
