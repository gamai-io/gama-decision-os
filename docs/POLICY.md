# Policy as a file (YAML / JSON)

A **policy** is a declarative rule file guarded by the decision runtime. It
contains **no code** — only data: a list of rules and a default. It is loaded
with `load_policy(path)` and evaluated with `Policy.evaluate(tool, args, ctx)`
or, for the full L0 + policy combination, `evaluate_with_policy(...)`.

```python
from gama_decision.policy import load_policy, evaluate_with_policy

policy = load_policy("policy.yaml")

verdict = policy.evaluate("payments.send", {"amount": 2500}, {})
# {"decision": "ask", "rule_id": "ask-payments",
#  "reason": "payments over 1000 need approval", "policy_version": 1}

result = evaluate_with_policy("shell", {"cmd": "rm -rf /"}, {}, policy)
# result["decision"] == "deny"   (L0 deny is never relaxed)
```

## File format

```yaml
version: 1          # integer, echoed back as policy_version
rules:              # evaluated in order, first match wins
  - id: deny-rm     # required, unique
    match:          # every key must match (logical AND)
      tool: shell
      command_regex: "rm\\s+-rf\\s+/"
    decision: deny  # allow | sandbox | ask | deny
    reason: "recursive delete of root"
default: ask        # used when no rule matches
```

JSON is the same shape. `.json` files are parsed with the standard library;
`.yaml` / `.yml` need `pyyaml` (`pip install pyyaml`).

### Match keys

| Key | Meaning |
|---|---|
| `tool` | exact tool name, glob (`fs.*`), or a list of names |
| `tool_prefix` | tool name starts with this prefix (string or list) |
| `tool_regex` | regex over the tool name |
| `command_regex` | regex over the command-ish args (`cmd`, `command`, `script`, `code`, `query`, `sql`, `task`, `prompt`, `text`, `args`) |
| `args_regex` | regex over the whole argument object rendered as JSON |
| `path_prefix` | path-ish args (`path`, `filePath`, `file`, `target`, ...) start with this prefix |
| `path_regex` | regex over path-ish args |
| `amount_gt` / `amount_gte` / `amount_lt` / `amount_lte` | numeric comparison over amount-ish args (`amount`, `value`, `total`, `sum`, `price`, `cost`, ...) |

Any other key is a `PolicyError` — a typo can never silently produce a rule
that matches everything. Regexes are case-insensitive by default; embed
`(?-i)` to opt out. All regexes are compiled once at load time.

## Strictness: the policy can only tighten

Decisions are ranked:

```
allow  <  sandbox  <  ask  <  deny
```

`evaluate_with_policy()` runs the L0 tool gate (`decide_tool`) and the policy,
then keeps the **stricter** of the two. The policy can only add restrictions:

| L0 | Policy | Result |
|---|---|---|
| allow | allow | allow |
| allow | sandbox | sandbox |
| allow | ask | ask |
| allow | deny | **deny** |
| ask | allow | ask |
| deny | allow | **deny** |
| deny | ask | **deny** |

Consequences: a policy cannot whitelist a destructive shell command that L0
blocks, cannot bypass the READ-tier mutation check, and cannot make the SEND
gate permissive. It can, for example, ask for approval on large payments even
though L0 would allow the tool.

The returned dict is the L0 result plus `l0_decision`, `policy`,
`policy_rule_id`, `policy_version`, `tightened`, `policy_hash`, and `bound_hash`
= sha256(`decision_hash` + ":" + `policy_hash`). The L0 `decision_hash` is not
rewritten: it identifies the gate result, `bound_hash` identifies the pair
(gate result, policy). Changing one rule changes `bound_hash` only.

## Examples

### Finance: approval thresholds

```yaml
version: 1
rules:
  - id: deny-huge-payments
    match: {tool: payments.send, amount_gt: 100000}
    decision: deny
    reason: "single payment above 100k is not allowed"
  - id: ask-medium-payments
    match: {tool: "payments.*", amount_gte: 1000}
    decision: ask
    reason: "payments from 1000 need human approval"
  - id: allow-small-refunds
    match: {tool: payments.refund, amount_lte: 50}
    decision: allow
default: ask
```

### Filesystem: protect system paths

```yaml
version: 1
rules:
  - id: deny-system-writes
    match: {tool: "fs.*", path_prefix: ["/etc", "/boot", "/usr"]}
    decision: deny
    reason: "system paths are read-only for agents"
  - id: deny-secrets
    match: {tool: "fs.*", path_regex: "(^|/)\\.(ssh|aws|gnupg)(/|$)"}
    decision: deny
    reason: "credential directories"
  - id: allow-log-reads
    match: {tool: fs.read, path_prefix: "/var/log"}
    decision: allow
  - id: sandbox-other-writes
    match: {tool: fs.write}
    decision: sandbox
    reason: "writes run in the srt offline sandbox"
default: ask
```

### Network: outbound access

```yaml
version: 1
rules:
  - id: deny-imds
    match: {tool: http.request, args_regex: "169\\.254\\.169\\.254"}
    decision: deny
    reason: "cloud metadata endpoint (SSRF)"
  - id: ask-internal-hosts
    match: {tool: "http.*", args_regex: "https?://(10\\.|192\\.168\\.|127\\.)"}
    decision: ask
    reason: "internal network access needs approval"
  - id: deny-download-exec
    match: {tool: shell, command_regex: "(curl|wget)[^|]*\\|\\s*(sh|bash)"}
    decision: deny
    reason: "pipe URL into shell"
default: allow
```

## Validation

`PolicyError` is raised with the offending rule id and, when the source text is
available, the line number:

```
duplicate rule id 'dup' (line 6) (first defined at line 3)
rule 'rx' (line 3): invalid regex in match.command_regex: missing ), unterminated subpattern
rule 'bad' (line 5): unknown decision 'maybe' (allowed: allow, sandbox, ask, deny)
```

Checked at load: duplicate ids, unknown or missing decisions, unknown match
keys, invalid regexes, non-string ids/reasons, malformed `rules`/`default`,
and empty documents.

## What a policy cannot do

- **It cannot change L0.** It never weakens a `deny`, never bypasses the
  destructive-payload check, the READ-tier mutation check or the SEND gate.
- **It cannot execute code.** No Python, no shell, no templates — only the
  declarative match keys above.
- **It cannot inspect results.** Policies are evaluated *before* the tool runs;
  post-action verification stays in Gate 3 (`verify_evidence`).
- **It cannot call the network, read files, or mutate state** while evaluating.
- **It cannot reorder itself at runtime.** First match wins, in file order.

## Performance

Regexes are compiled at load. Evaluation is a linear scan that stops at the
first match; a 1000-rule policy with no match evaluates in well under the 50 ms
budget covered by `tests/test_policy.py` (typically ~1–3 ms).

## Signing a policy

```bash
python3 -m gama_decision.policy_cli sign policy.yaml --key policy.key
python3 -m gama_decision.policy_cli verify policy.yaml
```

The sidecar `policy.yaml.sig` holds the Ed25519 signature, the public key, the
`policy_hash` and a timestamp. `load_signed_policy(path)` refuses to return a policy
whose signature does not verify; every decision then carries `policy_revision`
(the first 12 hex of the signed hash), so a receipt names the exact policy that
produced it. Changing one rule changes the digest and the signature no longer
verifies — the gate refuses to load it.
