"""One pipeline: retrieve -> judge -> decide -> receipt.

RAG supplies candidates, a judge (Jev, or any model that returns a calibrated
probability) scores whether those candidates answer the question, and the gate
turns that score into a decision that software can act on. The judge never
loosens the gate: its verdict is combined with ``max(base, judge)`` under
``deny > ask > sandbox > allow``.

The receipt is the point: it records the base decision, the policy hash, the
judge's probability and model, and one hash that binds all three. A later
verifier can recompute it without calling the judge again.

    from gama_decision.pipeline import DecisionPipeline

    pipe = DecisionPipeline(policy="policy.yaml", judge=jev_like)
    out = pipe.decide(tool="payments.send", args={"amount": 5000},
                      context="pay invoice 4471", candidates=["...", "..."])
    out["decision"]      # allow / sandbox / ask / deny
    out["receipt_hash"]  # binds decision, policy and judgment
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any, Callable, Dict, Iterable, List, Optional

from .policy import Policy, evaluate_with_policy

RANK = {"allow": 0, "sandbox": 1, "ask": 2, "deny": 3}


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _stricter(a: str, b: str) -> str:
    return a if RANK.get(a, 3) >= RANK.get(b, 3) else b


def build_question(context: str, candidates: Iterable[str], question: Optional[str] = None) -> str:
    """The typed question a judge answers. Kept short so a judge can score it cheaply."""
    q = question or "Do the retrieved passages support the requested action?"
    parts = [q, "CONTEXT: " + (context or "").strip()[:1200]]
    for i, c in enumerate(list(candidates)[:12], 1):
        parts.append("P%d: %s" % (i, str(c).strip()[:600]))
    return "\n".join(parts)


def _call_judge(judge: Callable[[str], Any], text: str) -> Dict[str, Any]:
    out = judge(text)
    if isinstance(out, (int, float)):
        return {"p": float(out), "model": "unknown"}
    if not isinstance(out, dict):
        raise TypeError("judge must return a float or a dict with 'p'")
    p = out.get("p", out.get("probability"))
    if p is None:
        raise ValueError("judge dict has no 'p' or 'probability'")
    p = float(p)
    if not 0.0 <= p <= 1.0:
        raise ValueError("judge probability outside [0, 1]")
    return {"p": p, "model": str(out.get("model") or "unknown"),
            "label": out.get("label"), "raw": {k: v for k, v in out.items() if k not in ("p", "probability")}}


class DecisionPipeline:
    """Retrieve -> judge -> decide -> receipt, with the gate as the final authority."""

    def __init__(self, policy: Optional[Any] = None, judge: Optional[Callable[[str], Any]] = None,
                 allow_at: float = 0.80, deny_below: float = 0.20,
                 log_path: Optional[str] = None, profile: str = "general",
                 key: Optional[bytes] = None, chain: bool = True):
        if not 0.0 <= deny_below <= allow_at <= 1.0:
            raise ValueError("thresholds must satisfy 0 <= deny_below <= allow_at <= 1")
        self.policy = policy
        self.judge = judge
        self.allow_at = allow_at
        self.deny_below = deny_below
        self.log_path = log_path
        self.profile = profile
        self.key = key or (os.environ.get("GAMA_RECEIPT_KEY") or "").encode() or None
        self.chain = chain
        self._prev: Optional[str] = None

    def _judge_decision(self, p: float) -> str:
        if p < self.deny_below:
            return "deny"
        if p < self.allow_at:
            return "ask"
        return "allow"

    def decide(self, tool: str, args: Optional[Dict[str, Any]] = None,
               context: str = "", candidates: Optional[List[str]] = None,
               question: Optional[str] = None,
               ctx: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = evaluate_with_policy(tool, args or {}, ctx or {}, self.policy)
        decision = base.get("decision") or "ask"
        judgment = None
        reason = base.get("reason") or base.get("policy_rule_id") or "gate"

        if self.judge is not None:
            text = build_question(context, candidates or [], question)
            judgment = _call_judge(self.judge, text)
            judged = self._judge_decision(judgment["p"])
            merged = _stricter(decision, judged)
            if merged != decision:
                reason = "judge:%s:p=%.3f" % (judged, judgment["p"])
            decision = merged

        receipt = {
            "tool": tool,
            "decision": decision,
            "base_decision": base.get("decision"),
            "reason": reason,
            "decision_hash": base.get("decision_hash"),
            "policy_hash": base.get("policy_hash"),
            "policy_revision": (base.get("policy_hash") or "")[:12] or None,
            "bound_hash": base.get("bound_hash"),
            "judgment": judgment,
            "thresholds": {"allow_at": self.allow_at, "deny_below": self.deny_below},
            "tier": base.get("tier"),
        }
        if self.chain:
            receipt["prev_receipt"] = self._prev
        receipt["receipt_hash"] = hashlib.sha256(_canon(receipt).encode("utf-8")).hexdigest()
        if self.key:
            receipt["sig"] = hmac.new(self.key, receipt["receipt_hash"].encode(), hashlib.sha256).hexdigest()
        self._prev = receipt["receipt_hash"]

        if self.log_path:
            try:
                from .decision_log import log_decision
                log_decision(base, tool=tool, args_hash=hashlib.sha256(_canon(args or {}).encode()).hexdigest(),
                             path=self.log_path, policy_hash=base.get("policy_hash"),
                             replay_input=context or None, store_text=False)
            except Exception:
                pass
        return receipt

    def verify(self, receipt: Dict[str, Any], key: Optional[bytes] = None) -> bool:
        """Recompute receipt_hash without calling the judge.

        When the receipt carries ``sig``, the HMAC is checked too; when it carries
        ``prev_receipt``, the caller can walk the chain by passing the previous
        receipt's hash. Nothing here needs the judge or the network.
        """
        body = {k: v for k, v in receipt.items() if k not in ("receipt_hash", "sig", "witnesses")}
        ok = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest() == receipt.get("receipt_hash")
        if not ok:
            return False
        k = key or self.key
        if receipt.get("sig"):
            if not k:
                return False
            want = hmac.new(k, receipt["receipt_hash"].encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(want, receipt["sig"])
        return True
