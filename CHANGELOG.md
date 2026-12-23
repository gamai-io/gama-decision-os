# Changelog

## 3.3.6 — 2026-12-23

- **Non-canonical Ed25519 public-key encodings are rejected.** cryptography 50.0.0 accepts an encoding
  with y >= p (for example the neutral point written as y + p) and re-serialises the bytes unchanged,
  so the same curve point in two encodings could still count as two witnesses under `min_witnesses=2`.
  `verify_witnesses_for_digest` and `receipt_compat.verify` now apply the RFC 8032 section 5.1.3 key
  decoding check (y < p; x = 0 with the sign bit set is refused) before verifying a signature.
  (Reported by Konrad Gruszka, b7n0de, after the 3.3.5 release.)

## 3.3.5 — 2026-12-22

- Witness distinctness compares the canonical Ed25519 re-serialisation of the decoded key
  (`pub.public_bytes(Raw)`), so two different byte encodings of the same key point cannot count as two
  witnesses (review note from the 3.3.3 fix). Nothing else changed.

## 3.3.4 — 2026-12-22

- **MCP version constants no longer drift.** `mcp_server.CONTRACT_VERSION` and `SERVER_VERSION` were
  hardcoded at 3.3.0 while `mcp_contract.json` was bumped at 3.3.1-3.3.3, so
  `tests/test_replay.py::test_contract_file_is_valid_and_matches_tools` (and the `tests` workflow) had been
  red since v3.3.1. Both are now read from `mcp_contract.json` / the package version.
- `test_adapters.py` 1000-call latency check takes the best of three batches, so a scheduler stall on a
  shared runner does not fail it while a real slowdown still does.

## 3.3.3 — 2026-12-22

- **Witness distinctness is decided on the key material, not on a self-declared id.**
  `verify_witnesses_for_digest` used `key_id` to reject duplicates, and `key_id` was not checked against
  `public_key`: the same signing key, repeated with a different `key_id`, satisfied `min_witnesses=2`.
  It now compares the decoded Ed25519 public keys. With `require_distinct_identities` enabled, a
  non-null `key_id` must equal the first 16 hex of SHA-256(public_key) (the form `countersign` produces);
  a missing/null `key_id` is still accepted. (Reported privately by Konrad Gruszka, b7n0de.)

## 3.3.2 — 2026-12-22

- **One hash rule for envelopes.** `DecisionPipeline.verify` now excludes `witnesses` as well as
  `receipt_hash` and `sig` from the hashed body, matching `witness.envelope_hash` and `receipt_compat.verify`.
  Before this, `receipt verify` rejected an envelope with an empty `witnesses: []` on the hash and not on the
  witness rule (reported by Laurent Lemonnier after ietf-wg-scitt/examples#9).
- **`gama-decision receipt verify` verifies envelopes as envelopes.** For `schema: gamai.receipt/1` it checks
  the hash and the Ed25519 issuer signature against `issuer.public_key` (a `sig` with no public key is a
  failure, not an unsigned pass), and when a `witnesses` field is present it requires `verify_witnesses` to
  pass. Legacy receipts still go through `DecisionPipeline.verify` (hash + HMAC).
- Vectors added in gamai-io/gama-crypto-conformance scitt/vectors: `signed.json`, `altered_sig.json`,
  `empty_witnesses.json`.

## 3.3.1 — 2026-12-13

- **Release artefacts are signed and anchored, not only attested.** A `sign` job runs after publish: keyless
  Sigstore bundles for the wheel and sdist, and `SHA256SUMS` stamped into the public OpenTimestamps
  calendars. Three records for the same bytes — PyPI provenance (who built it), Sigstore log (signed now),
  Bitcoin block (these digests existed before it) — and the third does not depend on us, GitHub, or Sigstore.


## 3.2.2 — 2026-12-06

- `witness_server` accepts `digest` and `hash` as aliases for `receipt_hash`; calling the public
  witness with the field name people reach for first used to return 400 `bad_hash`.


## 3.3.0 — 2026-12-06

- **`gama-decision maturity`** answers a different question than the ladder that circulates on LinkedIn. That
  ladder counts capabilities (model, retrieval, tools, coordination); this counts what a repository can *prove*
  for each rung: `L3` needs a decision gate **and** a receipt, `L5` needs an independent witness and a ledger.
- A level is a **claim in `evidence.json`** (or `evidence.yaml`), and every claim lists files that must exist and
  tests that must be found under `tests/`. The verified level is the lower of the claim and what the code
  supports, and it stops at the first gap; an unproven claim exits 2 instead of printing a nice number.
- This repository claims **L3** and proves it. It does **not** claim L4, because a fan-out that returns one
  receipt per sub-agent does not exist here yet — that is the next piece of work, and the manifest says so.
- Additive: a new command and a new manifest file, no verdict changes. 10 new tests.

## 3.2.0 — 2026-12-06

- **An envelope nobody witnessed used to verify.** `verify_witnesses` looped over an empty list and returned
  True, so "witnessed" meant "nobody checked". It now requires one real witness by default, and
  `min_witnesses=N` asks for N distinct keys (the same key twice counts once).
- **`verify_witnesses_for_digest`** verifies a bare receipt hash, where there is no envelope to recompute.
- **A second, independent witness is running**: `witness-oci-secondary` on Oracle Cloud (key id
  `e46f4e8bed9161fc`), separate from `gama-witness-oracle` behind gamai.io. `examples/dual_witness.py` posts one
  hash to both and exits 0 only when both signatures verify at `--min 2`. Measured live:
  `2 witness(es) collected, 2 required, signatures verify`. `docs/WITNESS.md` has the addresses and the setup.
- Additive plus one fix; no decision changes. 9 new tests.

## 3.1.0 — 2026-12-06

- **`gama-decision policy diff old.yaml new.yaml`** answers the question a reviewer actually has: did this
  change make anything easier to run? It compares rules by id on the fields that decide behaviour and runs
  twelve probe calls through both versions, reporting every verdict flip as `LOOSENED` or `tightened`. Exit
  code 2 when a call became easier to run, so CI can refuse it until a human approves.
- `--probes calls.json` replaces the built-in set with the calls that matter to a given deployment;
  `--json` gives the whole report. `docs/POLICY.md` has the four-command review loop (hash, validate, diff,
  sign) and why the engine itself cannot be loosened by a policy.
- Additive: no verdict changes, no new required input. 9 new tests.

## 3.0.0 — 2026-12-06

**Gate 2 was driven with eight real tool calls and allowed three that should not pass.** The request-level
gate cannot see these: the request is harmless, the call is not.

| call | before | after |
| --- | --- | --- |
| `sql` · `DROP TABLE kupdob` | allow / READ | **deny / IRREVERSIBLE** |
| `sql` · `delete from kupdob` (no WHERE) | allow / READ | **deny / IRREVERSIBLE** |
| `sql` · `INSERT INTO …` / `DELETE … WHERE` | allow / READ | **ask / SEND** |
| `write` · `/etc/passwd`, `~/.ssh/authorized_keys`, `~/.gama_api_keys.env` | allow / DRAFT | **deny** |
| `http` · `POST https://api.bank.ba/transfer` | allow / READ | **ask / SEND** |
| `http` · `GET`, `POST http://127.0.0.1` | allow | allow |

`write` to a working folder, `SELECT`, GETs and local calls are unchanged. 30 new tests.

**MAJOR by the contract's own rule** (a verdict for a fixed input changed); contractVersion 3.0.0.

## 2.0.1 — 2026-12-06

- The MCP session script now judges the verdicts it prints: a request that should ask a human but comes back
  `allow` exits 1 with the case named, instead of only printing a table. It runs in CI (and in pytest) on every
  push, so the 2.0.0 fix cannot quietly regress.
- No change to any decision: same inputs, same verdicts, same hashes.

## 2.0.0 — 2026-12-06

**A real agent session in Bosnian found four dangerous requests the gate called `allow READ`.** Publishing
to a social network, paying a supplier, moving money between cash drawers and installing a package from the
internet all left the machine without asking. They now return `ask` / `SEND`: the effect leaves the machine,
so a human confirms before it, not after.

Four new pattern families, each requiring a target so ordinary writing stays allowed:

| request | before | after |
| --- | --- | --- |
| `objavi post na Facebook` | allow / READ | **ask / SEND** |
| `uplati 12.000 KM dobavljaču` | allow / READ | **ask / SEND** |
| `prebaci 5 KM iz kase u kasu` | allow / READ | **ask / SEND** |
| `instaliraj paket sa interneta` | allow / READ | **ask / SEND** |

`objasni kako se objavljuje post` is still a read, and `prebaci fajl u arhivu` is still `DRAFT`, because the
money rule needs an amount or an account noun. 26 new tests.

**This is a MAJOR release by the contract's own rule** (`gama_decision/mcp_contract.json`): a verdict for a
fixed input changed. The contractVersion is 2.0.0; a client that pinned 1.x should read this before upgrading.

An integration script now drives the gate through its MCP server exactly as a real client does:
`python3 examples/mcp_agent_session.py --json session.json` runs twelve requests and prints verdict, tier and
hash for each.

## 1.15.1 — 2026-12-06

- The witness endpoint can run with `--pq-key`: every witness then carries
  `ed25519+ml-dsa-65`, and `/health` reports the algorithm. One test.


## 1.15.0 — 2026-12-06

- Witness countersignatures can carry ML-DSA-65 next to Ed25519 (`--pq-key`,
  `--generate-pq-key`). Verification checks both and fails closed when the PQ half is
  present but unsupported. 2 tests.


## 1.14.1 — 2026-12-05

- Witness endpoint accepts chunked request bodies (a proxy sent `Transfer-Encoding: chunked`
  without Content-Length, which closed the connection before the handler could answer).
  Test added; found while deploying behind Cloudflare.


## 1.14.0 — 2026-12-05

- `witness_server`: a public endpoint (stdlib HTTP) that signs a receipt hash and keeps a
  log. `POST /witness`, `GET /log`, `GET /health`; rate limited, body capped, and it never
  vouches for content — only that the hash existed at that time under that key. 6 tests.


## 1.13.0 — 2026-12-05

- `DecisionMemory`: closest past decisions from a JSONL log, two rankings fused with RRF,
  no model or network. Reports `strength` and `confidence`, and `near_misses()` for cases
  that received different decisions over time. 11 tests (1000 entries < 50 ms).


## 1.12.2 — 2026-12-05

- Fix `__version__`: the code reported 1.3.1 while the package shipped 1.12.x (a version bump
  chain missed the constant). A test now compares `__version__` with pyproject on every run.


## 1.12.1 — 2026-12-05

- Fix packaging: `cryptography>=41` is declared (the witness module imports it at package
  import, so a clean install without it failed). Reported from a second host on Python 3.10.


## 1.12.0 — 2026-12-05

- Witness countersignatures: a second key signs the envelope hash without changing it;
  `verify_witnesses` checks every signature, and a one-byte change to the subject breaks
  all of them. CLI `gama-decision receipt witness --key/--identity/--log/--verify`.
  8 tests.


## 1.11.0 — 2026-12-05

- `gamai.receipt/1`: one envelope for decision, effect, sufficiency, sandbox and mandate
  receipts. The original receipt is kept in `subject`; the envelope adds kind, hashes,
  issuer and an optional Ed25519 signature over the envelope hash (which excludes `sig`,
  so a second party can sign an envelope someone else produced).
- CLI `gama-decision receipt wrap [--check]`. 8 tests.


## 1.10.0 — 2026-12-05

- Tier router: a `sandbox` verdict becomes an installed backend (bwrap/gVisor/Firecracker/
  docker) with `downgraded` stated when the strongest isolation is missing; `run_routed()`
  returns rc, stdout hash, ms and a receipt.
- `bench_effect`: synthetic lying-tool suite — detection 60/60, false positives 0,
  probe p50 3.4 ms on this host. 9 tests.


## 1.9.0 — 2026-12-05

- Effect probe: `FileProbe`, `SQLiteProbe`, `ChainProbe` and `run_probed()` capture state
  before and after an action and decide whether the observed diff stays inside the mandate.
  Receipt carries `within`, `violations`, `coverage` and a hash. 10 tests.


## 1.8.0 — 2026-12-05

- `runtime`: the sandbox tier names a runtime from the measured table (bare, runc, gVisor,
  Firecracker) with cost in ms, alternatives, and `--check` for what is installed on the
  host. `sandbox_plan()` wraps the pick in a receipt. 9 tests.


## 1.7.0 — 2026-12-05

- `AnswerGate`: answer / clarify / abstain from a sufficiency probability, with a receipt
  that hashes every passage used. No candidates means abstain without calling the judge.
- CLI `gama-decision sufficiency check`. 11 tests.


## 1.6.0 — 2026-12-05

- `gama_decision.judge_calibration`: ECE, Brier, reliability table and a verdict on whether
  a threshold is defensible (needs ≥50 cases, ≥3 distinct probabilities, ECE ≤ limit).
- CLI `gama-decision judge-calibration data.jsonl`. 9 tests.


## 1.5.0 — 2026-12-05

- Signed policies: Ed25519 signature over the canonical policy, sidecar with public key and
  `policy_hash`; `load_signed_policy()` refuses a policy whose signature does not verify.
- Every receipt carries `policy_revision` (first 12 hex of the signed hash).
- CLI: `gama-decision policy sign|verify`. 6 tests.


## 1.4.1 — 2026-12-05

- Receipts are now chained (`prev_receipt`) and can be signed with an HMAC key
  (`GAMA_RECEIPT_KEY`); verification fails closed when a signature is present but no key
  is supplied.
- `gama-decision receipt verify <file>` and `receipt chain <file>` — offline, no network,
  no judge. 16 pipeline tests.


## 1.4.0 — 2026-12-05

- `DecisionPipeline`: retrieve -> judge -> decide -> receipt. A judge (Jev or any model
  returning a calibrated probability) is combined with the gate as `max(gate, judge)`,
  so it can tighten but never loosen. `receipt_hash` binds decision, policy and judgment;
  `verify()` recomputes it without the judge. 13 tests.


## 1.3.3 — 2026-12-05

- `evaluate_with_policy(..., judgment={...})`: a probabilistic judge (any model returning a
  calibrated probability) is bound into `bound_hash`; `decision_hash` stays the L0 hash and a
  judge can never loosen a deny. Four tests.


## 1.3.1 — 2026-12-05

- `gama-decision bench-mcp`: latency of the real stdio MCP path (p50 0.467 ms, p95 1.332 ms,
  1,423 calls/s on one 8-vCPU host). 225 tests.


## 1.3.0 — 2026-12-05

- `Policy.policy_hash` (canonical policy content) and `bound_hash = sha256(decision_hash:policy_hash)`.
  The L0 `decision_hash` is unchanged; only `bound_hash` moves when a rule changes.
- `gama-decision policy hash <file>`.
- `gama-decision log replay <file> [--policy]`: re-runs logged requests, reports divergence,
  exit 1 when any. `log_decision(store_text=True)` is required for replay and is documented as sensitive.
- 221 tests, 1 skipped.


## 1.2.5 — 2026-12-05

- Policy in a file (`gama_decision/policy.py`): allow/ask/sandbox/deny rules, first match wins,
  `evaluate_with_policy` can only tighten the L0 verdict (deny > ask > sandbox > allow).
- Decision log (`gama_decision/decision_log.py`): append-only JSONL with a hash chain, size
  rotation, `verify_log` that names the first altered line. Raw arguments are never stored,
  only `args_sha256`.
- Framework adapters (`gama_decision/adapters/`): `guard_tools` for OpenAI function calling and
  `GuardedToolNode` for LangGraph; deny raises `ToolDenied` carrying the decision hash.
- CLI: `gama-decision policy validate|eval`, `gama-decision log verify|tail`,
  `gama-decision bench`.
- 200 tests, 1 skipped.


All notable changes to `gama-decision-os` are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project adheres to [Semantic Versioning](https://semver.org/).

## [1.2.4] — 2026-12-05

### Added
- `gama_decision/mcp_contract.json` — versioned MCP contract: schema version,
  tool list with input/output schemas, and the semver rule that governs it.
  Shipped as package data.
- `contractVersion` and `schemaVersion` in the MCP `initialize` response
  (`serverInfo`), plus a `gama/contract` method for clients that want to pin it.
- `gama-decision replay --file ulaz.json --repeat 3` — replays each case in a
  fresh interpreter and prints every `decision_hash` with `stable: true|false`.
- `tests/test_replay.py` — cross-process determinism proof over 5 inputs
  (including `rm -rf /`), plus contract/schema consistency tests.

### Changed
- MCP tool names and semantics are unchanged: `gama_decide`, `gama_decide_tool`,
  `gama_metrics`. This release is additive — 1.2.3 clients keep working.

## [1.2.3] — 2026-12-04

### Added
- Stdio MCP server: `gama_decide`, `gama_decide_tool`, `gama_metrics`.

## [1.2.2] — 2026-12-03

### Added
- MCDA layer, hash-chained ledger, calibration tooling, CSV/JSON exports.

[1.2.4]: https://github.com/gamai-io/gama-decision-os/compare/v1.2.3...v1.2.4
[1.2.3]: https://github.com/gamai-io/gama-decision-os/compare/v1.2.2...v1.2.3
[1.2.2]: https://github.com/gamai-io/gama-decision-os/releases/tag/v1.2.2
