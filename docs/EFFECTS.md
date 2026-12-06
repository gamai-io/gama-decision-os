# Effect probe: Gate 3 reads what changed

A tool can return `{"ok": true}` while the filesystem, the database or the network did
something else. The probe captures state before and after the action, diffs it, and decides
whether the observed effect stays inside the mandate.

```python
from gama_decision import FileProbe, run_probed

probe = FileProbe(roots=["/srv/out"], allowed_prefixes=["/srv/out"])
out = run_probed(probe, action=lambda: write("/srv/out/a.txt"),
                 mandate={"paths": ["/srv/out"], "max_changes": 5})
out["within"]      # True / False
out["violations"]  # ["outside_mandate:/srv/other/x"]
out["coverage"]    # {"roots": [...], "files": 12, "truncated": false}
out["receipt_hash"]
```

## What is checked

| probe | observes | catches |
|---|---|---|
| `FileProbe` | sha256 of every file under the roots | created / modified / removed outside the mandate |
| `SQLiteProbe` | row count and hash per table | a table outside the mandate, or too many rows changed |
| `ChainProbe` | several probes at once | the action that stays inside one surface and leaks in another |

## What `within` does not mean

`within: true` means "nothing outside the mandate was observed under the roots we
watched". It does not mean the action was harmless: if a path is outside `roots`, the
probe never saw it, and `coverage` is the field that says so. A valid signature on a
receipt with narrow coverage still only proves what was observed.

## Limits to state in a report

- the action can escape the sandbox; then the probe is blind, not wrong
- temporary files and timestamps create noise; normalize before comparing
- for the first version, cover the sandbox path and two effect types (files, SQL rows)

## Tier router: the sandbox verdict becomes a backend

```python
from gama_decision.tier_router import route, run_routed
plan = route({"decision": "sandbox"}, {"irreversible": True})
out = run_routed(plan, "echo hello")
out["backend"]        # bwrap / gvisor / firecracker / docker — whichever is installed
out["stdout_sha256"]  # evidence of what ran
out["ms"]
```

When the strongest requested isolation is not installed, the plan says `downgraded: true`
and names the backend it used — it never silently pretends. `gama-decision tier --check`
lists what is available; `--command "..."` runs it.

Measured on this host: bwrap `echo hello` in 201 ms; network access inside bwrap fails by
construction (`--unshare-net`), which the test asserts.

## Benchmark: does the probe catch a lying tool?

```bash
python3 -m gama_decision.bench_effect --n 120
# {"cases":120,"violations":60,"detected":60,"detection_rate":1.0,
#  "false_positives":0,"probe_p50_ms":3.4,"probe_p95_ms":8.8,"overhead_ratio":15.4}
```

The suite mixes benign writes, writes outside the mandate, a tool that claims to write and
writes nothing, and a "read" that writes outside. The label is computed from the case, not
from the probe; the probe never sees it. Overhead is ~3 ms per action against a 0.22 ms
file write — report the absolute number, not the ratio, when the action is trivial.

## One envelope for every receipt

```bash
gama-decision receipt wrap receipts.json          # -> gamai.receipt/1
gama-decision receipt wrap receipts.json --check  # verify an envelope
```

`gamai.receipt/1` keeps the original receipt inside `subject` (so nothing is rewritten),
adds `kind` (decision / effect / sufficiency / sandbox / mandate), the hashes it already
carried, the issuer and an optional Ed25519 signature over the envelope hash. A verifier
reads one shape; an old verifier still reads the original fields.

The envelope hash excludes `sig`, so the signature can be added after the hash is
computed — that is what lets a second party sign an envelope someone else produced.

## Witness: a second party confirms the receipt existed

```bash
gama-decision receipt witness env.json --generate-key witness.key
gama-decision receipt witness env.json --key witness.key --identity node-b --log witness.jsonl
gama-decision receipt witness env.json --verify
# {"ok": true, "checked": 1, "witnesses": 1}
```

The envelope hash excludes `sig` and `witnesses`, so a witness signs the same hash the
producer computed and nothing else changes. Two witnesses can sign in any order; the hash
stays the same. Changing one byte of the subject invalidates every witness signature,
because the hash they signed no longer matches.

This is the piece Tracekit lists as missing ("no public witness is running yet"): the
mechanism exists here, and a public witness is just a node with a key and a log.

## The public witness

`https://gamai.io/witness` runs the endpoint above with its own key (`key_id 735f7461968401ef`).

```bash
curl -s -X POST https://gamai.io/witness -H 'content-type: application/json' \
  -d '{"receipt_hash":"<64 hex>"}'
# {"ok":true,"witness":{"identity":"gama-witness-oracle","key_id":"...","public_key":"...","sig":"...","at":"..."}}
curl -s https://gamai.io/witness/health
curl -s 'https://gamai.io/witness/log?limit=20'
```

It signs the hash you send and keeps a log; it does not vouch for the content. Send a
`User-Agent` header — the edge rejects requests without one (a bare `python-urllib`
request gets 403 before it reaches the service).

## Post-quantum witness

A witness entry can carry an ML-DSA-65 signature next to Ed25519:

```bash
gama-decision receipt witness env.json --key w.key --identity node-b \
  --pq-key w.pq --log witness.jsonl
gama-decision receipt witness env.json --verify
```

The entry then has `"alg": "ed25519+ml-dsa-65"`, `pq_public_key` and `pq_sig`; verification
checks both, and a missing ML-DSA build fails closed instead of skipping the PQ half.
`--generate-pq-key w.pq` creates the key (requires `cryptography>=45`).
