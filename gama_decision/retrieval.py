"""Retrieval for decisions: what did we decide last time we saw something like this?

A gate decides; memory helps the caller ask a better question. This module indexes
past decisions (the JSONL log this package already writes), finds the closest ones
by two independent rankings — token overlap and character trigrams — and fuses them
with reciprocal rank fusion. No model, no network, no embeddings: a laptop with a
log file is enough.

    from gama_decision.retrieval import DecisionMemory

    mem = DecisionMemory.from_log("decisions.jsonl")
    out = mem.suggest("pay invoice 4471 to Supplier 221", k=5)
    out["prior"]        # {"allow": 0, "ask": 3, "deny": 2}
    out["similar"][0]   # {"text": ..., "decision": ..., "hash": ...}

The suggestion is advisory. The gate still decides, and the receipt still records
which decision was actually taken.
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

WORD = re.compile(r"[a-z0-9_]+", re.I)
MAX_TEXT = 400


def _tokens(text: str) -> List[str]:
    return WORD.findall((text or "").lower())[:64]


def _trigrams(text: str) -> set:
    t = re.sub(r"\s+", " ", (text or "").lower())[:MAX_TEXT]
    return {t[i:i + 3] for i in range(max(0, len(t) - 2))}


def rrf(rankings: Sequence[Sequence[int]], k: int = 60) -> List[Tuple[int, float]]:
    """Reciprocal rank fusion over several rankings of the same item ids."""
    scores: Dict[int, float] = {}
    for ranking in rankings:
        for pos, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + pos)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


class DecisionMemory:
    def __init__(self, entries: Iterable[Dict[str, Any]]):
        self.entries: List[Dict[str, Any]] = []
        for e in entries:
            text = e.get("text") or e.get("query") or e.get("note") or ""
            decision = e.get("decision") or e.get("verdict")
            if not text or not decision:
                continue
            self.entries.append({
                "text": str(text)[:MAX_TEXT],
                "decision": str(decision),
                "hash": e.get("decision_hash") or e.get("hash"),
                "ts": e.get("ts") or e.get("created_at"),
                "tool": e.get("tool"),
                "_tok": _tokens(str(text)),
                "_tri": _trigrams(str(text)),
            })

    @classmethod
    def from_log(cls, path: str) -> "DecisionMemory":
        rows = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
        return cls(rows)

    def _rank_tokens(self, query: str) -> List[int]:
        q = set(_tokens(query))
        if not q:
            return []
        scored = []
        for i, e in enumerate(self.entries):
            inter = len(q & set(e["_tok"]))
            if inter:
                scored.append((inter / math.sqrt(len(e["_tok"]) + 1), i))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [i for _, i in scored]

    def _rank_trigrams(self, query: str) -> List[int]:
        q = _trigrams(query)
        if not q:
            return []
        scored = []
        for i, e in enumerate(self.entries):
            inter = len(q & e["_tri"])
            if inter:
                scored.append((inter / math.sqrt(len(e["_tri"]) + 1), i))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [i for _, i in scored]

    def suggest(self, query: str, k: int = 5) -> Dict[str, Any]:
        rankings = [r for r in (self._rank_tokens(query), self._rank_trigrams(query)) if r]
        if not rankings:
            return {"similar": [], "prior": {}, "suggestion": None,
                    "reason": "no_history", "indexed": len(self.entries)}
        fused = rrf(rankings)[:k]
        similar = [{
            "text": self.entries[i]["text"],
            "decision": self.entries[i]["decision"],
            "hash": self.entries[i]["hash"],
            "tool": self.entries[i]["tool"],
            "score": round(score, 6),
        } for i, score in fused]
        prior: Dict[str, int] = {}
        for s in similar:
            prior[s["decision"]] = prior.get(s["decision"], 0) + 1
        top = max(prior.items(), key=lambda kv: kv[1])[0]
        # A prior is a hint, not a verdict: say how thin it is.
        strength = prior[top] / len(similar)
        return {
            "similar": similar,
            "prior": prior,
            "suggestion": top,
            "strength": round(strength, 3),
            "confidence": "low" if len(similar) < 3 or strength < 0.6 else "moderate",
            "indexed": len(self.entries),
        }

    def near_misses(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Cases where the same text got different decisions over time — the useful ones."""
        seen: Dict[str, List[Dict[str, Any]]] = {}
        for e in self.entries:
            key = " ".join(sorted(set(e["_tok"])))
            seen.setdefault(key, []).append(e)
        out = []
        for group in seen.values():
            decisions = {g["decision"] for g in group}
            if len(decisions) > 1:
                out.append({"text": group[0]["text"], "decisions": sorted(decisions),
                            "count": len(group)})
        out.sort(key=lambda x: -x["count"])
        return out[:limit]


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-decision retrieve")
    ap.add_argument("--log", required=True, help="JSONL decision log")
    ap.add_argument("--query", required=True)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--near-misses", action="store_true")
    a = ap.parse_args(argv)
    mem = DecisionMemory.from_log(a.log)
    if a.near_misses:
        print(json.dumps(mem.near_misses(), ensure_ascii=False, indent=1))
        return 0
    print(json.dumps(mem.suggest(a.query, a.k), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
