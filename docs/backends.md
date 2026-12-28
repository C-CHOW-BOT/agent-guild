# Configuring Execution Backends

Each role specifies its own `backend` block in `roles/<name>/role.json` (or via `role_overrides` in `guild.json`), making cross-vendor review trivial.

## CLI Backends (Coding Agents)

| `kind` | Default command | Notes |
|---|---|---|
| `claude` | `["claude", "-p", "--model", "<model>"]` | Requires Claude Code CLI signed in |
| `codex` | `["codex", "exec", "--model", "<model>", "-"]` | Requires OpenAI Codex CLI signed in |
| `gemini` | `["gemini", "-m", "<model>", "-p"]` | Requires Gemini CLI signed in |
| `dsh` | `["dsh", "run", "--model", "<model>"]` | Requires DeepSeek Harness CLI |
| `shell` | Custom `command: [...]` | Prompt sent via `stdin`, output read from `stdout` |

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
