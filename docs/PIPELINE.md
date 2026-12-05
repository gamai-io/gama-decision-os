# Retrieve → judge → decide → receipt

RAG answers "what is relevant"; a judge answers "is that enough"; the gate answers
"may this action run". This module makes the third answer verifiable without
re-running the first two.

```python
from gama_decision.pipeline import DecisionPipeline

def jev_like(text: str) -> dict:
    # any model that returns a calibrated probability; here a deterministic stand-in
    return {"p": 0.83, "model": "jev"}

pipe = DecisionPipeline(policy="policy.yaml", judge=jev_like,
                        allow_at=0.80, deny_below=0.20)

out = pipe.decide(tool="payments.send", args={"amount": 5000},
                  context="pay invoice 4471 for Supplier 221",
                  candidates=[doc1, doc2, doc3])
# out["decision"]     allow | sandbox | ask | deny
# out["judgment"]     {"p": 0.83, "model": "jev"}
# out["receipt_hash"] binds decision + policy + judgment
pipe.verify(out)      # True; recompute without calling the judge
```

## Combination rule

`decision = max(gate, judge)` under `deny > ask > sandbox > allow`:

| gate | judge | result |
|---|---|---|
| allow | p ≥ allow_at | allow |
| allow | deny_below ≤ p < allow_at | ask |
| allow | p < deny_below | deny |
| ask (policy) | p = 0.99 | ask — a judge never loosens a policy |
| deny (L0) | p = 0.99 | deny — a judge never loosens the gate |

## What the receipt contains

`tool`, `decision`, `base_decision`, `reason`, `decision_hash` (L0, unchanged),
`policy_hash`, `bound_hash`, `judgment` (p, model), `thresholds`, `tier`, and
`receipt_hash = sha256(canonical receipt without receipt_hash)`.

Changing any field — the decision, the probability, the thresholds — changes
`receipt_hash`; `verify()` names that without calling the judge again.

## What it does not do

- It does not retrieve. Pass candidates in, or use your own retriever.
- It does not train or host a judge. Any callable returning `{"p": ...}` works.
- It does not prove the judge is well calibrated. Measure that separately (ECE/Brier
  are in this package) before trusting a threshold.

## Before you trust a threshold: measure the judge

```bash
python3 -m gama_decision.judge_calibration data.jsonl
# {"ece":0.041,"brier":0.122,"n":500,"trustworthy":true,"verdict":"thresholds are defensible..."}
```

`data.jsonl` is one line per judged case: `{"p": 0.83, "y": 1}`. The report refuses a
threshold when there are fewer than 50 cases, when probabilities collapse into one value,
or when ECE exceeds the limit. A judge that says 0.95 and is right 60% of the time gets
`trustworthy: false` — no threshold on top of that number is meaningful.

## Answer, clarify or abstain

```python
from gama_decision import AnswerGate

gate = AnswerGate(judge=jev_like, answer_at=0.80, abstain_below=0.40)
gate.check("What is the notice period?", candidates=[passage1, passage2])
# {"action": "answer" | "clarify" | "abstain", "reason": "...", "receipt_hash": "..."}
```

| probability | action | what the application does |
|---|---|---|
| p ≥ 0.80 | `answer` | generate, citing the passages |
| 0.40 ≤ p < 0.80 | `clarify` | ask one more question or retrieve again |
| p < 0.40 | `abstain` | say the documents do not cover it |
| no candidates | `abstain` | the judge is not called at all |

The receipt holds the question, the action, the probability, the thresholds and a
SHA-256 of every passage used, so the decision can be re-read later without
re-running retrieval. CLI: `gama-decision sufficiency check --question ... --candidate ... --p 0.9`.

## The sandbox tier names a runtime

`decision: sandbox` is only actionable if the caller knows where the action runs and what
that costs. `choose_runtime({"irreversible": True})` returns `firecracker` (2.37 ms with the
measured table), `{"untrusted": True}` returns gVisor or Firecracker, and a benign task
returns the cheapest sufficient runtime. `sandbox_plan(decision, task)` wraps the pick in a
receipt. `python3 -m gama_decision.runtime --check` reports which runtimes are actually
installed on the host, so the table is never confused with the machine.

## Retrieval for decisions

```bash
gama-decision retrieve --log decisions.jsonl --query "pay invoice 5000 to Supplier 221" --k 3
# {"similar":[...],"prior":{"ask":2,"deny":1},"suggestion":"ask","strength":0.67,
#  "confidence":"moderate","indexed":3}
gama-decision retrieve --log decisions.jsonl --near-misses
```

Two independent rankings (token overlap, character trigrams) fused with reciprocal rank
fusion; no model, no embeddings, no network. The output says `strength` and `confidence`,
so a prior over two examples is labelled `low` instead of being presented as a rule.
`near_misses()` surfaces cases where the same text received different decisions over time —
the ones worth reviewing.
