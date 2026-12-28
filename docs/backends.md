# Configuring Execution Backends

Each role specifies its own `backend` block in `roles/<name>/role.json` (or via `role_overrides` in `guild.json`), making cross-vendor review straightforward.

## CLI Backends (Coding Agents)

Default commands adapt automatically to `role.readonly` (writable workspace for Builders, read-only permissions for Scout / Judge / Planner). Omit `model` (or set `"default"`) to use each CLI's signed-in default model.

| `kind` | Builder (`readonly: false`) | Read-Only (`readonly: true`) | Verification Status |
|---|---|---|---|
| `claude` | `claude -p --no-session-persistence --permission-mode acceptEdits [--model <m>]` (stdin) | `claude -p --no-session-persistence --permission-mode plan --disallowedTools Edit Write NotebookEdit [--model <m>]` (stdin) | **Live verified** on Claude Code `2.1.354` (Builder created files; read-only refused writes and read files) |
| `codex` | `codex exec --skip-git-repo-check -s workspace-write -C <work_dir> [-m <m>] -` (stdin) | `codex exec --skip-git-repo-check -s read-only -C <work_dir> [-m <m>] -` (stdin) | CLI args & trusted-dir bypass verified on `codex-cli 0.153.4`; not live-tested with an OpenAI API key |
| `dsh` | `dsh --profile headless --permission-mode workspace-write --approval-policy never -` (stdin) | `dsh --profile headless --permission-mode read-only --approval-policy never -` (stdin) | Headless entry verified on `dsh 0.2.3-alpha.2` (custom profile via `extra.profile`); not live-tested with a DeepSeek API key |
| `gemini` | `gemini [-m <m>] -p <prompt>` | `gemini [-m <m>] -p <prompt>` | **Experimental (untested against live CLI)** — verify on your local Gemini CLI version before production use |
| `shell` | Custom `command: [...]` (stdin) | Custom `command: [...]` (stdin) | **Verified**; command string is pre-audited by `guard.check_command()` before spawning |

## Direct HTTP Backends (Zero SDK Dependencies)

### OpenAI-Compatible (`openai`)
Works with OpenAI, DeepSeek API, OpenRouter, Together, Ollama, and vLLM:
```json
{
  "kind": "openai",
  "model": "deepseek-chat",
  "vendor": "deepseek",
  "base_url": "https://api.deepseek.com/v1",
  "api_key_env": "DEEPSEEK_API_KEY",
  "timeout_sec": 180
}
```

### Anthropic (`anthropic`)
```json
{
  "kind": "anthropic",
  "model": "claude-sonnet-4-20250514",
  "vendor": "anthropic",
  "api_key_env": "ANTHROPIC_API_KEY",
  "timeout_sec": 180
}
```

## Optional DeepSeek Harness (`dsh-superagent`) Bridge

If you already operate separate `dsh-superagent` services, `agent_guild.dsh_bridge` provides `call_dsh_api()` and `process_verdict_file()` using the same 5-dimension rubric and stop-rule engine (including protection against empty `must_fix` rework loops).
