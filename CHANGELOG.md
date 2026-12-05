# Changelog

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
