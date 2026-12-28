# Agent Guild

*Standalone, zero-dependency multi-agent co-evolution harness — Builder, Judge, Scout, Planner, and any custom role you add.*

[中文说明](README.md) · [English](README.en.md) · [Architecture](docs/architecture.md) · [Custom Roles](docs/custom-roles.md) · [Backends](docs/backends.md) · [Lessons Learned](docs/lessons-learned.md)

**Agent Guild** is a standalone, zero-external-dependency Python 3.10+ multi-agent engineering harness built around **role separation, independent cross-vendor review, fail-closed gap gates, and bounded self-evolving memory**.

Unlike brittle two-bot chat loops or vendor-locked prototypes, Agent Guild scales cleanly to **N specialized agents**:
- **Built-in roles**: `builder` (executes & fixes, never self-reviews or self-merges), `judge` (independent cross-vendor reviewer with 5-dimension 100-pt rubric & P0/P1 hard veto), `scout` (read-only patrol/auditor emitting structured gaps), and `planner` (optional upfront decomposition).
- **Extensible to N roles**: scaffold `security`, `docs`, `qa`, or any custom role in one command (`agent-guild roles add <name>`).
- **Pluggable backends**: Claude Code CLI, OpenAI Codex CLI, Gemini CLI, DeepSeek Harness (`dsh`), OpenAI-compatible HTTP APIs (DeepSeek, OpenRouter, Ollama, vLLM), Anthropic HTTP API, arbitrary shell commands, and a deterministic offline `mock` backend.
- **Anti-loop rework state machine**: unbounded rework rounds governed by 3 hard stop conditions — pass (`>=85` with zero P0/P1, or P2-only `>=80` with critical dims `>=15`), score fails to improve (`score <= previous_score`), or human decision / empty fix list.
- **Permanent-ID Gap Ledger**: one JSON file per gap (`GAP-XXXX.json`), `flock` locking, atomic `0600` writes, symlink hazard refusal, and a fail-closed release gate (exit `0` pass / `2` blocked / `3` corrupt).
- **Bounded Memory & Nightly Dreaming**: hard-capped `MEMORY.md` (250 lines) + `playbook.md` (40 rules) + `CHANGELOG.md`, updated from factual 24h ticket/score/gap digests without touching code.
- **Built-in Loopback Web Console & REST API**: local inbox dispatch, GitHub HMAC-SHA256 webhook, live dashboard, and one-click gap resolution.

## 30-Second Quick Start

```bash
git clone https://github.com/C-CHOW-BOT/agent-guild.git
cd agent-guild

# Run offline 4-agent E2E demo (zero pip dependencies)
PYTHONPATH=src python3 -m agent_guild demo --workspace /tmp/guild-demo

# Or install editable CLI
pip install -e .
agent-guild demo --workspace /tmp/guild-demo

# Launch the loopback web dashboard
agent-guild serve --workspace /tmp/guild-demo --port 8780
```

Open `http://127.0.0.1:8780/` to inspect roles, ticket rounds, score trends, and the permanent-ID gap ledger.

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Security Note

Read-only role guards (`PATH` shims, command pattern audits, and `git pre-push` hooks) are operational guardrails, not kernel-level isolation. For strong isolation, run each role under a dedicated OS user or container.

## License

[MIT](LICENSE)
