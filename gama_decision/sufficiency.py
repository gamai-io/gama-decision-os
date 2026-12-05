"""Answer, clarify or abstain — the sufficiency decision that comes before generation.

A retrieval pipeline can find ten passages and still not hold enough evidence to
answer. The usual fix is a prompt that says "if unsure, say so", which is exactly
the instruction models follow least reliably. This module makes the decision
explicit and binds it into a receipt:

    answer    evidence is sufficient and the judge is confident
    clarify   evidence is thin or the judge is unsure: ask one more question
    abstain   the candidates cannot support an answer at all

The judge is any callable returning a calibrated probability (Jev, Cohere-style
reranker, or a local model). The receipt records the action, the probability, the
thresholds and a hash of every candidate, so a later reader can tell what the
decision was based on without re-running retrieval.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Dict, Iterable, List, Optional


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _call_judge(judge: Callable[[str], Any], text: str) -> Dict[str, Any]:
    out = judge(text)
    if isinstance(out, (int, float)):
        return {"p": float(out), "model": "unknown"}
    if not isinstance(out, dict):
        raise TypeError("judge must return a float or a dict with 'p'")
    p = out.get("p", out.get("probability"))
    if p is None:
        raise ValueError("judge dict has no 'p'")
    p = float(p)
    if not 0.0 <= p <= 1.0:
        raise ValueError("probability outside [0, 1]")
    return {"p": p, "model": str(out.get("model") or "unknown")}


class AnswerGate:
    """Turn a sufficiency probability into answer / clarify / abstain."""

    def __init__(self, judge: Callable[[str], Any], answer_at: float = 0.80,
                 abstain_below: float = 0.40, min_passages: int = 1):
        if not 0.0 <= abstain_below <= answer_at <= 1.0:
            raise ValueError("thresholds must satisfy 0 <= abstain_below <= answer_at <= 1")
        self.judge = judge
        self.answer_at = answer_at
        self.abstain_below = abstain_below
        self.min_passages = min_passages

    def check(self, question: str, candidates: Iterable[str],
              question_to_judge: Optional[str] = None) -> Dict[str, Any]:
        passages = [str(c).strip() for c in candidates if str(c).strip()]
        hashes = [hashlib.sha256(p.encode("utf-8")).hexdigest() for p in passages]
        text = question_to_judge or (
            "Do the passages below contain enough to answer the question exactly?\n"
            "QUESTION: %s\n%s" % (question, "\n".join(
                "P%d: %s" % (i, p[:600]) for i, p in enumerate(passages, 1))))

        if len(passages) < self.min_passages:
            judgment = {"p": 0.0, "model": "none"}
            action, reason = "abstain", "no_candidates"
        else:
            judgment = _call_judge(self.judge, text)
            if judgment["p"] < self.abstain_below:
                action, reason = "abstain", "judge_below_abstain:%.3f" % judgment["p"]
            elif judgment["p"] < self.answer_at:
                action, reason = "clarify", "judge_between_thresholds:%.3f" % judgment["p"]
            else:
                action, reason = "answer", "judge_above_answer:%.3f" % judgment["p"]

        receipt = {
            "question": question,
            "action": action,
            "reason": reason,
            "judgment": judgment,
            "passages": len(passages),
            "passage_hashes": hashes,
            "thresholds": {"answer_at": self.answer_at, "abstain_below": self.abstain_below},
        }
        receipt["receipt_hash"] = hashlib.sha256(_canon(receipt).encode("utf-8")).hexdigest()
        return receipt

    def verify(self, receipt: Dict[str, Any]) -> bool:
        body = {k: v for k, v in receipt.items() if k != "receipt_hash"}
        return hashlib.sha256(_canon(body).encode("utf-8")).hexdigest() == receipt.get("receipt_hash")
