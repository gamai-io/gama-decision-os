# Policy as code: review a rule change without reading YAML

A policy sits on top of the L0 gate and can only make things stricter (`max(L0, policy)` under
`deny > ask > sandbox > allow`, in `policy.py::evaluate_with_policy`). A *change* between two versions can still
loosen: remove an `ask`, delete a path rule, widen a regex. That is what this page is for.

## The four commands a reviewer runs

```bash
gama-decision policy hash    policy.yaml            # the canonical hash that goes in the changelog
gama-decision policy validate policy.yaml           # parse + rule count, non-zero on a malformed file
gama-decision policy diff    policy-v1.yaml policy-v2.yaml
gama-decision policy sign    policy-v2.yaml --key approver.key --out policy-v2.yaml.sig
```

`diff` prints the rule edits and, more importantly, the calls whose verdict changed:

```
policy 53242983c0a4 -> 25508e3c33fe
rules: +0 -1 ~0   probes: 12
  removed rule  pay-big
  LOOSENED   payments.send {"amount": 50000}: ask -> allow

1 call(s) became easier to run; a reviewer must approve this change.
```

Exit codes: `0` nothing became easier to run, `2` something did, `1` a file could not be parsed. CI can run it
on every pull request that touches a policy file and refuse the loosening until a human approves.

## What the diff looks at

1. **Rules by id** — added, removed, changed. A change is compared on the fields that decide behaviour
   (decision, tools, prefixes, regex sources, amounts); comments and line numbers do not count.
2. **Twelve probe calls** — `shell ls`, `shell rm -rf`, `SELECT`, `DROP TABLE`, `write /tmp`, `write /etc/passwd`,
   `write ~/.ssh/authorized_keys`, `mail`, `GET`, external `POST`, a small and a large payment. A rule that only
   matters for one of them cannot disappear unnoticed.
3. **Your own probes** — `--probes calls.json`:

```json
{"probes": [
  {"tool": "payments.send", "args": {"amount": 250000}},
  {"tool": "shell", "args": {"command": "systemctl restart gama"}}
]}
```

A removed rule that no probe reaches is still listed under `removed_rules`, but it is not called a loosening —
only a verdict flip is, because only a flip can be proven.

## Recording the approval

`diff --json` writes the report; append the review to the decision ledger so the approval has a hash and a time:

```bash
gama-decision policy diff old.yaml new.yaml --json > review.json
gama-decision ledger log    --input review.json      # if you keep the review as an MCDA decision
gama-decision policy sign   new.yaml --key approver.key
```

The three artefacts together — policy hash, signed file, diff report — are what an auditor reads. None of them
requires the reviewer to understand the engine.

## Why the engine cannot be loosened by a policy

`evaluate_with_policy` takes `max(L0, policy)`. A policy that says `allow` where L0 says `deny` still yields
`deny`; a policy cannot whitelist a destructive command, cannot lift the READ-tier mutation check, and cannot
make the SEND gate permissive. The diff exists for the opposite direction: a policy version that removes its own
restrictions.
