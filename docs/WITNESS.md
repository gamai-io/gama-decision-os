# Two witnesses

A witness is a host with its own key that signs a receipt hash and appends it to a log. It never sees the
document: it signs 32 bytes. One witness answers "this hash existed at this time and nobody rewrote the
receipt". Two witnesses on two hosts answer it even when one host is lost, compromised, or simply lies.

## What the client requires

`verify_witnesses(envelope)` requires **one** real witness by default. An envelope whose `witnesses` list is
empty used to verify, because the loop had nothing to check — that is fixed in 3.2.0, and it is the kind of bug
that turns "witnessed" into decoration.

Ask for two when the stakes are two:

```python
from gama_decision.witness import verify_witnesses
verify_witnesses(envelope, min_witnesses=2)          # two distinct keys, or False
```

A key counted twice is one witness, not two: if the same `key_id` appears in two entries,
`require_distinct_identities` (default on) refuses the receipt. Turn it off only when you really mean "the same
operator signed twice".

A bare hash has no envelope to recompute, so `verify_witnesses_for_digest(digest, witnesses, min_witnesses=2)`
checks the signatures against the digest itself.

## The two witnesses we run (2026-12-06)

| | primary | secondary |
| --- | --- | --- |
| URL | `https://gamai.io/witness` | `http://100.96.186.2:8801/witness` (tailnet only) |
| identity | `gama-witness-oracle` | `witness-oci-secondary` |
| key id | `735f7461968401ef` | `e46f4e8bed9161fc` |
| algorithm | ed25519 + ML-DSA-65 | ed25519 |
| host | Contabo (behind the site) | Oracle Cloud, systemd unit `gama-witness-secondary` |
| key lives | not on the web host | `/home/ubuntu/witness/key.json`, `0600`, on the node |

Different machines, different administrators of the key material, no shared secret. The secondary listens only
on the tailnet address, so it is not reachable from the internet — a witness that anyone can query is a witness
that anyone can spam.

## Collecting and verifying

```bash
H=$(sha256sum invoice.pdf | cut -d' ' -f1)
python3 examples/dual_witness.py --hash "$H" \
    --witness https://gamai.io/witness \
    --witness http://100.96.186.2:8801/witness \
    --min 2 --json receipt-witnessed.json
```

Measured on 2026-12-06:

```
receipt 8e289e7a57c63ccf
  ok     https://gamai.io/witness            gama-witness-oracle     735f7461968401ef  2026-12-06T15:11:13Z
  ok     http://100.96.186.2:8801/witness    witness-oci-secondary   e46f4e8bed9161fc  2026-12-06T15:11:13Z

2 witness(es) collected, 2 required, signatures verify
```

Exit code 0 only when every URL answered *and* the signatures verify at the requested count. A missing witness
is a failure, not a smaller number.

## What this does not solve

The witnesses prove a hash existed; they say nothing about whether the document is genuine or the numbers are
right — that is the gate's job upstream. And two hosts under one operator are still one operator: the value is
that a single compromised machine cannot rewrite history, not that the operator is incorruptible.
