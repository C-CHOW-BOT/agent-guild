# Changelog

## v0.1.0 (2026-12-28)

- Initial standalone open-source release of **Agent Guild** (renamed and rebuilt from the earlier dual-agent documentation blueprint into a self-contained N-agent co-evolution harness).
- Built-in roles: `builder`, `judge`, `scout` (read-only), and `planner`, plus `agent-guild roles add` for arbitrary custom roles.
- Pluggable execution backends: `mock`, `shell`, `claude`, `codex`, `gemini`, `openai`, `anthropic`, `dsh`.
- 5-dimension 100-point rubric, P0/P1 hard veto, monotonic-progress rework stop rules, and 7-day `scores.jsonl` ledger.
- Permanent-ID single-file-per-gap ledger (`GAP-XXXX.json`) with `flock` locking, atomic `0600` writes, symlink refusal, and fail-closed release gate.
- Bounded memory (`MEMORY.md`, `playbook.md`, `CHANGELOG.md`) and nightly dreaming/calibration cycle.
- Loopback HTTP API, local inbox, GitHub HMAC-SHA256 webhook, GitHub poller, and self-contained live Web Dashboard.
