# Performance: latency and audit-log cost

Measured on the release machine with the public core (no host classifiers, no
network, `GAMA_DECISION_L0=1`). Numbers are indicative, not a cross-hardware
guarantee — re-run on your own hardware.

- Host: 8 vCPU AMD EPYC (KVM), Linux 6.8, Python 3.12.3, CPython
- Date: 2026-12-05
- Command: `python3 -m gama_decision.bench --n 10000 --json`
- Inputs: a **distinct prompt per call**, cycling READ / DRAFT / SEND /
  IRREVERSIBLE. The L0 cache is therefore cold and the measurement covers the
  real classification path, not a dictionary hit.

## Results (n = 10,000 per gate)

All values in milliseconds.

| Gate | p50 | p95 | p99 | max | mean | calls/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `decide_request` (Gate 1, cold cache) | 0.116 | 0.259 | 0.908 | 45.35 | 0.156 | 6,411 |
| `decide_tool` (Gate 2) | 0.011 | 0.042 | 0.061 | 1.24 | 0.016 | 63,018 |
| `decide_request` (cache hit) | 0.0043 | 0.0061 | 0.0195 | 0.53 | 0.0047 | 200,913 |

A second identical run moved p50/p95/p99 by less than ~0.02 ms / 0.02 ms /
0.22 ms (`decide_request`: 0.118 / 0.242 / 0.691; `decide_tool`: 0.011 / 0.044 /
0.071), so the table is repeatable within roughly ±25 % on p99.

## Why these numbers differ from `docs/BENCHMARK.md`

`BENCHMARK.md` measures **three fixed strings after warm-up**, so every timed
call is a cache hit (a few microseconds). This file measures **10,000 unique
strings**, so every call runs `match_destructive`, the tier heuristics,
`extract_dsf_slots` (which compiles regexes per call) and calibration.
Both are true; they answer different questions:

- cache hit → what the harness pays on a repeated prompt;
- cold classification → what a customer pays on a new prompt.

## What moves the numbers

1. **Cache (`BH_DECISION_CACHE_TTL_S`, default 300 s).** A hit is a dict lookup
   plus a shallow copy: ~40× cheaper than a cold call. Real traffic with a
   repetitive prompt mix lands between the two rows above.
2. **Calibration profile.** `BH_DECISION_CALIB_FILE` / `BH_DECISION_TEMP` change
   `CALIB_TEMP`, which changes the softmax arithmetic but not the tier logic.
   Impact is below measurement noise here (all values are single-digit µs of
   math).
3. **`BH_SPECULATIVE_URL`.** Unset by default, and that is what the table
   measures. If you wire a speculative classifier, Gate 1 costs one network
   round-trip (`BH_SPECULATIVE_TIMEOUT`, default 0.15 s) and that dominates
   everything else.
4. **GC pauses and scheduler noise.** p50/p95 are stable, but `max` is
   20–400× p50 because of a single GC pass or a descheduled vCPU. Do not treat
   `max` as steady-state latency; size timeouts off p99.
5. **Python build / CPU.** CPython 3.11+ is noticeably faster on the regex-heavy
   path than 3.9. Re-run on the target interpreter before quoting numbers.

## Audit log (`gama_decision.decision_log`)

`DecisionLog.write()` is deliberately outside the hot path: it does an
`fsync` per line and re-reads the tail to chain `prev_hash`, so it is
disk-bound. Measured separately on the same host (2,000 sequential writes,
no rotation, plain disk):

| Operation | p50 | p95 | max | writes/s |
| --- | ---: | ---: | ---: | ---: |
| `DecisionLog.write` (one JSONL line, fsync) | 2.84 ms | 10.60 ms | 74.4 ms | ~246 |

Implication: **log decisions asynchronously** (queue + one writer, or our
`log_decision` from a background thread). At ~250 writes/s a synchronous audit
write would dominate Gate 1. Rotation is size-based (default 10 MB → `.1`,
keeping 3 segments); the chain stays continuous across segments and
`verify_log()` checks all of them.

## Reproduce

```bash
python3 -m gama_decision.bench --n 10000            # human table
python3 -m gama_decision.bench --n 10000 --json     # machine-readable
python3 -m gama_decision.bench --n 10000 --out perf.json
```

`verify_log` is linear in the number of surviving lines (it re-hashes every
entry and re-checks every chain link). On this host, a 10.5 MB segment with
35,112 entries verifies in **0.87 s** (≈0.025 ms/line, measured). That is an
audit-time cost, not a per-decision cost.

## MCP path (stdio), measured 2026-12-05

`python3 -m gama_decision.bench_mcp --n 300` — one `tools/call` per request, unique inputs:

| transport | p50 | p95 | p99 | max | calls/s |
|---|---:|---:|---:|---:|---:|
| stdio JSON-RPC | 0.467 ms | 1.332 ms | 2.106 ms | 39.04 ms | 1,423 |

The in-process gate is 0.116 ms p50; the extra ~0.35 ms is the pipe, JSON encode/decode and one
process round trip. `max` is a scheduler outlier, not steady state.
