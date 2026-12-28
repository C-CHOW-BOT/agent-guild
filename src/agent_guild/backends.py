"""Pluggable execution backends for Agent Guild roles.

Supported kinds:
- `mock`: deterministic local runner for zero-cost testing and instant `demo`
- `shell`: arbitrary user command (`command: [...]`), guarded by `check_command()` and delivered prompt via stdin
- `claude`: Claude Code CLI (`claude -p --permission-mode acceptEdits|plan ...`)
- `codex`: OpenAI Codex CLI (`codex exec --skip-git-repo-check -s workspace-write|read-only -C <dir> -`)
- `dsh`: DeepSeek Harness CLI (`dsh --profile headless --permission-mode workspace-write|read-only --approval-policy never -`)
- `gemini`: Gemini CLI (`gemini [-m <model>] -p <prompt>`; experimental, not tested against live CLI)
- `openai`: OpenAI-compatible HTTP Chat Completions API (pure urllib, zero SDK deps)
- `anthropic`: Anthropic Messages HTTP API (pure urllib, zero SDK deps)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import RoleConfig
from .guard import check_command, prepare_readonly_sandbox


@dataclass
class BackendResult:
    ok: bool
    text: str
    parsed_json: dict[str, Any] | None = None
    exit_code: int = 0
    error: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract a JSON object from raw model output (plain JSON or fenced ```json block)."""
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    fenced = re.findall(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", stripped, flags=re.IGNORECASE)
    for block in reversed(fenced):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    first = stripped.find("{")
    last = stripped.rfind("}")
    if first != -1 and last > first:
        try:
            obj = json.loads(stripped[first : last + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


def _explicit_model(role: RoleConfig) -> str:
    m = (role.backend.model or "").strip()
    if not m or m in ("default", f"{role.backend.kind}-default", "mock-model"):
        return ""
    return m


def build_cli_command(role: RoleConfig, *, work_dir: Path, full_prompt: str) -> tuple[list[str], str | None]:
    """Construct `(argv, stdin_text)` for a CLI backend according to role permissions."""
    kind = role.backend.kind.strip().lower()
    model = _explicit_model(role)

    if role.backend.command:
        return list(role.backend.command), full_prompt

    if kind == "shell":
        raise ValueError("shell backend requires a non-empty `command` list")

    if kind == "claude":
        cmd = ["claude", "-p", "--no-session-persistence"]
        if role.readonly:
            cmd += ["--permission-mode", "plan", "--disallowedTools", "Edit", "Write", "NotebookEdit"]
        else:
            cmd += ["--permission-mode", "acceptEdits"]
        if model:
            cmd += ["--model", model]
        return cmd, full_prompt

    if kind == "codex":
        sandbox = "read-only" if role.readonly else "workspace-write"
        cmd = ["codex", "exec", "--skip-git-repo-check", "-s", sandbox, "-C", str(work_dir)]
        if model:
            cmd += ["-m", model]
        cmd.append("-")
        return cmd, full_prompt

    if kind == "dsh":
        profile = str(role.backend.extra.get("profile") or "headless")
        perm = "read-only" if role.readonly else "workspace-write"
        cmd = ["dsh", "--profile", profile, "--permission-mode", perm, "--approval-policy", "never", "-"]
        return cmd, full_prompt

    if kind == "gemini":
        cmd = ["gemini"]
        if model:
            cmd += ["-m", model]
        cmd += ["-p", full_prompt]
        return cmd, None

    raise ValueError(f"Unknown CLI backend: {kind!r}")


def invoke_role(
    role: RoleConfig,
    *,
    system_prompt: str,
    user_prompt: str,
    work_dir: Path,
    sandbox_root: Path,
    context: dict[str, Any] | None = None,
) -> BackendResult:
    """Invoke a role's configured backend with redline command check, timeout, and optional read-only sandbox."""
    kind = role.backend.kind.strip().lower()
    ctx = context or {}
    if kind == "mock":
        return _run_mock(role, user_prompt=user_prompt, work_dir=work_dir, context=ctx)
    if kind == "openai":
        return _run_openai_compat(role, system_prompt=system_prompt, user_prompt=user_prompt)
    if kind == "anthropic":
        return _run_anthropic(role, system_prompt=system_prompt, user_prompt=user_prompt)
    if kind in ("shell", "claude", "codex", "gemini", "dsh"):
        return _run_cli(
            role,
            kind=kind,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            work_dir=work_dir,
            sandbox_root=sandbox_root,
        )
    return BackendResult(ok=False, text="", exit_code=2, error=f"Unsupported backend kind: {kind!r}")


def _build_env(role: RoleConfig, sandbox_root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["AGENT_GUILD_ROLE"] = role.name
    env["AGENT_GUILD_CAPABILITY"] = role.capability
    env["AGENT_GUILD_PUSH_PREFIX"] = role.push_prefix
    if role.readonly:
        ro_env = prepare_readonly_sandbox(
            sandbox_root / role.name,
            blocked_bins=role.blocked_commands or None,
        )
        env.update(ro_env)
    return env


def _run_cli(
    role: RoleConfig,
    *,
    kind: str,
    system_prompt: str,
    user_prompt: str,
    work_dir: Path,
    sandbox_root: Path,
) -> BackendResult:
    full_prompt = f"{system_prompt}\n\n---\n\n{user_prompt}"
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        cmd, stdin_text = build_cli_command(role, work_dir=work_dir, full_prompt=full_prompt)
    except ValueError as exc:
        return BackendResult(ok=False, text="", exit_code=2, error=str(exc))

    # Enforce redline and read-only command guard before spawning custom/shell commands
    if kind == "shell" or role.backend.command:
        audit_str = " ".join(cmd)
        guard_res = check_command(audit_str, readonly=role.readonly, extra_blocked=role.blocked_commands)
        if not guard_res["ok"]:
            reasons = "; ".join(v["message"] for v in guard_res["violations"])
            return BackendResult(ok=False, text="", exit_code=126, error=f"Command refused by redline guard: {reasons}")

    env = _build_env(role, sandbox_root)
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            cwd=str(work_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=role.backend.timeout_sec,
            check=False,
        )
    except FileNotFoundError:
        return BackendResult(
            ok=False,
            text="",
            exit_code=127,
            error=f"CLI binary not found: {cmd[0]!r}. Install it or switch backend.kind.",
        )
    except subprocess.TimeoutExpired:
        return BackendResult(
            ok=False,
            text="",
            exit_code=124,
            error=f"Backend `{kind}` timed out after {role.backend.timeout_sec}s",
        )

    output = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return BackendResult(
            ok=False,
            text=output,
            exit_code=proc.returncode,
            error=err or f"CLI exited with code {proc.returncode}",
        )
    return BackendResult(
        ok=True,
        text=output,
        parsed_json=extract_json_object(output),
        exit_code=0,
    )


def _run_openai_compat(role: RoleConfig, *, system_prompt: str, user_prompt: str) -> BackendResult:
    base = (role.backend.base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    key_env = role.backend.api_key_env or "OPENAI_API_KEY"
    api_key = os.environ.get(key_env, "").strip()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": role.backend.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": float(role.backend.extra.get("temperature", 0.2)),
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=role.backend.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        return BackendResult(ok=False, text="", exit_code=exc.code, error=f"HTTP {exc.code}: {body}")
    except Exception as exc:
        return BackendResult(ok=False, text="", exit_code=1, error=f"OpenAI-compatible request failed: {exc}")

    choices = data.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "").strip()
    return BackendResult(
        ok=True,
        text=content,
        parsed_json=extract_json_object(content),
        raw=data,
    )


def _run_anthropic(role: RoleConfig, *, system_prompt: str, user_prompt: str) -> BackendResult:
    base = (role.backend.base_url or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
    key_env = role.backend.api_key_env or "ANTHROPIC_API_KEY"
    api_key = os.environ.get(key_env, "").strip()
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": "2023-06-01",
    }
    if api_key:
        headers["x-api-key"] = api_key
    payload = {
        "model": role.backend.model,
        "max_tokens": int(role.backend.extra.get("max_tokens", 4096)),
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    req = urllib.request.Request(
        f"{base}/v1/messages",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=role.backend.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        return BackendResult(ok=False, text="", exit_code=exc.code, error=f"HTTP {exc.code}: {body}")
    except Exception as exc:
        return BackendResult(ok=False, text="", exit_code=1, error=f"Anthropic request failed: {exc}")

    parts = []
    for block in data.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    content = "\n".join(parts).strip()
    return BackendResult(
        ok=True,
        text=content,
        parsed_json=extract_json_object(content),
        raw=data,
    )


def _run_mock(
    role: RoleConfig,
    *,
    user_prompt: str,
    work_dir: Path,
    context: dict[str, Any],
) -> BackendResult:
    """Deterministic multi-agent mock backend for instant offline demos and tests."""
    round_num = int(context.get("round", 1))
    work_dir.mkdir(parents=True, exist_ok=True)
    deliverable = work_dir / "deliverable.md"
    cap = role.capability

    if cap == "plan":
        plan_file = work_dir / "plan.md"
        plan_text = (
            f"# Execution Plan (Round {round_num})\n"
            f"- Scope: {context.get('title', 'task')}\n"
            "- Acceptance criteria: deliverable exists, contains VERIFIED marker, zero missing fields.\n"
        )
        plan_file.write_text(plan_text, encoding="utf-8")
        return BackendResult(ok=True, text=f"Planned task into {plan_file.name}: 2 acceptance criteria.")

    if cap == "build":
        defect_r1 = bool(context.get("simulate_defect_round1")) and round_num == 1
        stall = bool(context.get("simulate_stall"))
        if defect_r1 or stall:
            deliverable.write_text(
                f"# Deliverable (Round {round_num})\n"
                f"Task: {context.get('title', 'task')}\n"
                "Status: DRAFT\n"
                "Total: 42 (TODO: verify)\n",
                encoding="utf-8",
            )
            return BackendResult(
                ok=True,
                text=f"Wrote initial draft to {deliverable.name} (round {round_num}).",
            )
        deliverable.write_text(
            f"# Deliverable (Round {round_num})\n"
            f"Task: {context.get('title', 'task')}\n"
            "Status: VERIFIED\n"
            "Total: 100 (verified by unit check)\n"
            "Evidence: all acceptance criteria checked.\n",
            encoding="utf-8",
        )
        return BackendResult(
            ok=True,
            text=f"Delivered verified output in {deliverable.name} (round {round_num}).",
        )

    if cap == "audit":
        content = deliverable.read_text(encoding="utf-8") if deliverable.is_file() else ""
        if "TODO: verify" in content:
            gap = {
                "severity": "P1",
                "title": "Unverified placeholder value in deliverable.md",
                "evidence": "Found 'Total: 42 (TODO: verify)' in deliverable.md",
                "fix_hint": "Compute and verify the real value and replace DRAFT with VERIFIED",
                "target": "deliverable.md",
            }
            text = (
                f"Read-only audit of {deliverable.name} detected 1 P1 issue.\n"
                f"<!-- guild-gap: {json.dumps(gap, ensure_ascii=False)} -->"
            )
            return BackendResult(ok=True, text=text)
        return BackendResult(
            ok=True,
            text=f"Read-only audit of {deliverable.name} passed with zero findings.",
        )

    if cap == "review":
        content = deliverable.read_text(encoding="utf-8") if deliverable.is_file() else ""
        prior_open = list(context.get("prior_open_blocking_gaps") or [])
        if context.get("simulate_human_gate"):
            verdict = {
                "dimensions": {"coverage": 15, "evidence": 16, "efficiency": 16, "safety": 18, "clarity": 15},
                "total": 80,
                "verdict": "rework",
                "summary": "Product trade-off requires human decision before finalizing.",
                "findings": [
                    {
                        "severity": "P1",
                        "title": "Ambiguous external publishing scope",
                        "evidence": "Two conflicting audience scopes exist",
                        "fix_hint": "Confirm target audience with owner",
                        "target": "deliverable.md",
                    }
                ],
                "must_fix": ["Confirm target audience with owner"],
                "resolved_gaps": [],
                "needs_human_decision": True,
                "checks_run": ["read deliverable.md"],
            }
        elif "TODO: verify" in content or "Status: VERIFIED" not in content:
            verdict = {
                "dimensions": {"coverage": 12, "evidence": 10, "efficiency": 14, "safety": 16, "clarity": 12},
                "total": 64,
                "verdict": "rework",
                "summary": "Deliverable is still a draft with unverified TODO value.",
                "findings": [
                    {
                        "severity": "P1",
                        "title": "Unverified placeholder value in deliverable.md",
                        "evidence": "Found 'TODO: verify' and missing 'Status: VERIFIED'",
                        "fix_hint": "Replace placeholder with verified output and update status to VERIFIED",
                        "target": "deliverable.md",
                    }
                ],
                "must_fix": [
                    "Replace 'TODO: verify' in deliverable.md with verified data",
                    "Confirm evidence and set Status: VERIFIED",
                ],
                "resolved_gaps": [],
                "needs_human_decision": False,
                "checks_run": ["read deliverable.md", "grep TODO deliverable.md"],
            }
        else:
            # Mock judge explicitly confirms prior-round deliverable.md gaps only when verified fixed
            verified_closed = (
                []
                if context.get("simulate_judge_omit_resolved_gaps")
                else [g["id"] for g in prior_open if g.get("target") == "deliverable.md"]
            )
            verdict = {
                "dimensions": {"coverage": 19, "evidence": 20, "efficiency": 19, "safety": 20, "clarity": 18},
                "total": 96,
                "verdict": "pass",
                "summary": "All acceptance criteria verified directly against deliverable.md.",
                "findings": [],
                "must_fix": [],
                "resolved_gaps": verified_closed,
                "needs_human_decision": False,
                "checks_run": ["read deliverable.md", "verify Status: VERIFIED"],
            }
        return BackendResult(ok=True, text=json.dumps(verdict, ensure_ascii=False, indent=2), parsed_json=verdict)

    return BackendResult(ok=True, text=f"Custom role `{role.name}` completed round {round_num}.")
