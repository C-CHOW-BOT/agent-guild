# Contributing to Agent Guild

Pull requests and issue reports are welcome!

## Development Setup

```bash
git clone https://github.com/C-CHOW-BOT/agent-guild.git
cd agent-guild
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Guidelines

1. Keep the core runtime **zero third-party dependency** (Python 3.10+ stdlib only).
2. Add unit tests for every new backend, guard rule, or rubric change.
3. Never commit secrets, tokens, or local state directories (`.guild/`, `*.sqlite`, `*.token`).
4. Run `PYTHONPATH=src python3 -m agent_guild demo --workspace /tmp/guild-check` before opening a PR.
