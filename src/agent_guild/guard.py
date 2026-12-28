"""Pre-flight Redline Gate, Read-Only Scout Sandbox, and Git Worktree Isolation."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .gaps import GapLedger

DANGEROUS_COMMAND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("root_recursive_delete", re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$)")),
    ("force_push_main", re.compile(r"\bgit\s+push\b[^\n]*(--force|-f)\b[^\n]*\b(main|master)\b")),
    ("self_service_restart", re.compile(r"\b(systemctl|service)\s+(restart|stop)\s+agent-guild\b")),
    ("pipe_curl_sh", re.compile(r"\b(curl|wget)\b[^\n]*\|\s*(ba)?sh\b")),
]

READONLY_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("git_write_op", re.compile(r"\bgit\s+(push|commit|merge|rebase|reset|cherry-pick|tag\s+-d)\b")),
    ("file_mutation", re.compile(r"\b(rm|mv|cp|chmod|chown|truncate|tee|dd|sed\s+-i|perl\s+-i)\b")),
    ("package_install", re.compile(r"\b(pip|npm|pnpm|yarn|apt|brew)\s+(install|uninstall|publish)\b")),
    ("shell_redirect_write", re.compile(r"(?<![0-9])(?<!--)>>?\s*[^&\s]")),
]

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_pat", re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._-]{20,}", re.IGNORECASE)),
]

DEFAULT_READONLY_BLOCKED_SHIMS = (
    "git-push-guard",
    "rm",
    "mv",
    "tee",
    "chmod",
    "chown",
    "dd",
    "truncate",
    "curl",
    "wget",
)


def check_command(
    command: str,
    *,
    readonly: bool = False,
    extra_blocked: list[str] | None = None,
) -> dict[str, Any]:
    """Validate a command against operational redlines (and read-only rules for Scout)."""
    violations: list[dict[str, str]] = []
    for name, pat in DANGEROUS_COMMAND_PATTERNS:
        if pat.search(command):
            violations.append({"rule": name, "message": f"Blocked by operational redline: {name}"})
    if readonly:
        for name, pat in READONLY_FORBIDDEN_PATTERNS:
            if pat.search(command):
                violations.append({"rule": f"readonly:{name}", "message": f"Blocked for read-only role: {name}"})
    for token in extra_blocked or []:
        tok = (token or "").strip()
        if not tok:
            continue
        pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(tok)}(?![A-Za-z0-9_-])")
        if pat.search(command):
            violations.append({"rule": "role_blocked", "message": f"Blocked by role policy: {tok}"})
    return {"ok": len(violations) == 0, "violations": violations}


def scan_secrets(text: str) -> list[dict[str, str]]:
    """Scan outgoing reports or files for leaked credentials and private keys."""
    hits: list[dict[str, str]] = []
    for name, pat in SECRET_PATTERNS:
        for m in pat.finditer(text or ""):
            sample = m.group(0)
            masked = sample[:6] + "..." + sample[-4:] if len(sample) > 12 else "***"
            hits.append({"rule": name, "match": masked})
    return hits


def check_report(
    summary: str,
    *,
    gaps_dir: Path | None = None,
    ticket_id: str | None = None,
    check_gaps: bool = True,
) -> dict[str, Any]:
    """Pre-delivery gate verifying no leaked secrets and zero open P0/P1 gaps."""
    violations: list[dict[str, Any]] = []
    for hit in scan_secrets(summary):
        violations.append(
            {
                "rule": f"secret_leak:{hit['rule']}",
                "message": f"Potential credential detected in report ({hit['match']}).",
            }
        )
    gap_gate: dict[str, Any] | None = None
    if check_gaps and gaps_dir is not None:
        code, gate_res = GapLedger(gaps_dir).gate(ticket_id=ticket_id)
        gap_gate = gate_res
        if code != 0:
            violations.append(
                {
                    "rule": "open_blocking_gaps",
                    "message": f"Release gate blocked: {gate_res.get('reason')}",
                }
            )
    return {
        "ok": len(violations) == 0,
        "pass": len(violations) == 0,
        "violations": violations,
        "gap_gate": gap_gate,
    }


def prepare_readonly_sandbox(sandbox_dir: Path, *, blocked_bins: list[str] | None = None) -> dict[str, str]:
    """Build a best-effort read-only shim PATH + git pre-push blocker for Scout roles.

    Note: PATH shims and git hooks are guardrails, not a kernel security boundary.
    For true OS-level isolation, run the read-only role under a dedicated OS user or container.
    """
    bin_dir = sandbox_dir / "readonly-bin"
    hooks_dir = sandbox_dir / "readonly-hooks"
    bin_dir.mkdir(parents=True, exist_ok=True)
    hooks_dir.mkdir(parents=True, exist_ok=True)

    # Pre-push hook that unconditionally refuses every push
    pre_push = hooks_dir / "pre-push"
    pre_push.write_text(
        "#!/bin/sh\necho 'agent-guild: push blocked for read-only role' >&2\nexit 1\n",
        encoding="utf-8",
    )
    os.chmod(pre_push, 0o755)

    gitconfig = sandbox_dir / "readonly.gitconfig"
    gitconfig.write_text(
        f"[core]\n\thooksPath = {hooks_dir}\n[credential]\n\thelper =\n",
        encoding="utf-8",
    )

    bins = list(blocked_bins or [b for b in DEFAULT_READONLY_BLOCKED_SHIMS if b != "git-push-guard"])
    for name in bins:
        if "/" in name or not name.strip():
            continue
        shim = bin_dir / name
        shim.write_text(
            f"#!/bin/sh\necho 'agent-guild: command `{name}` is blocked in read-only role' >&2\nexit 126\n",
            encoding="utf-8",
        )
        os.chmod(shim, 0o755)

    return {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_NOSYSTEM": "1",
        "AGENT_GUILD_READONLY": "1",
    }


def create_isolated_worktree(
    repo_dir: Path,
    worktree_dir: Path,
    *,
    branch_name: str,
    base_ref: str = "HEAD",
) -> Path:
    """Create an isolated git worktree on a dedicated branch so tickets never collide."""
    if not (repo_dir / ".git").exists():
        raise ValueError(f"Not a git repository: {repo_dir}")
    worktree_dir.parent.mkdir(parents=True, exist_ok=True)
    if (worktree_dir / ".git").exists():
        return worktree_dir
    cmd = ["git", "-C", str(repo_dir), "worktree", "add", "-b", branch_name, str(worktree_dir), base_ref]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {res.stderr.strip()}")
    return worktree_dir
