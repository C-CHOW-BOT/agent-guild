"""Guild configuration and extensible N-role loader."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PIPELINE = ["builder", "scout", "judge"]
VALID_CAPABILITIES = (
    "plan",
    "build",
    "review",
    "audit",
    "merge",
    "dispatch",
    "custom",
)


@dataclass
class BackendConfig:
    """How an agent role invokes its underlying model or coding CLI."""

    kind: str = "mock"  # mock | shell | claude | codex | gemini | openai | anthropic | dsh
    model: str = "mock-model"
    vendor: str = "mock"
    command: list[str] = field(default_factory=list)
    base_url: str = ""
    api_key_env: str = ""
    timeout_sec: int = 300
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "BackendConfig":
        raw = data or {}
        kind = str(raw.get("kind", "mock"))
        model = str(raw.get("model", f"{kind}-default"))
        vendor = str(raw.get("vendor") or _infer_vendor(kind, model))
        return cls(
            kind=kind,
            model=model,
            vendor=vendor,
            command=list(raw.get("command", [])),
            base_url=str(raw.get("base_url", "")),
            api_key_env=str(raw.get("api_key_env", "")),
            timeout_sec=int(raw.get("timeout_sec", 300)),
            extra=dict(raw.get("extra", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "model": self.model,
            "vendor": self.vendor,
            "command": self.command,
            "base_url": self.base_url,
            "api_key_env": self.api_key_env,
            "timeout_sec": self.timeout_sec,
            "extra": self.extra,
        }


@dataclass
class RoleConfig:
    """Declarative specification for one agent role in the guild."""

    name: str
    title: str
    capability: str  # plan | build | review | audit | merge | dispatch | custom
    description: str = ""
    enabled: bool = True
    readonly: bool = False
    can_merge: bool = False
    can_self_review: bool = False
    max_concurrency: int = 4
    push_prefix: str = ""
    blocked_commands: list[str] = field(default_factory=list)
    backend: BackendConfig = field(default_factory=BackendConfig)
    prompts: dict[str, str] = field(default_factory=dict)
    directory: Path | None = None

    @classmethod
    def load(cls, role_dir: Path) -> "RoleConfig":
        meta_path = role_dir / "role.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Role manifest not found: {meta_path}")
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        name = str(raw.get("name") or role_dir.name).strip()
        if not name or "/" in name or ".." in name:
            raise ValueError(f"Invalid role name: {name!r}")
        capability = str(raw.get("capability", "custom"))
        if capability not in VALID_CAPABILITIES:
            raise ValueError(
                f"Invalid capability {capability!r} for role {name}; expected one of {VALID_CAPABILITIES}"
            )
        prompts: dict[str, str] = {}
        for prompt_name in ("communication", "scope", "delivery", "rubric"):
            p = role_dir / f"{prompt_name}.md"
            if p.is_file():
                prompts[prompt_name] = p.read_text(encoding="utf-8").strip()
        return cls(
            name=name,
            title=str(raw.get("title", name.title())),
            capability=capability,
            description=str(raw.get("description", "")),
            enabled=bool(raw.get("enabled", True)),
            readonly=bool(raw.get("readonly", False)),
            can_merge=bool(raw.get("can_merge", False)),
            can_self_review=bool(raw.get("can_self_review", False)),
            max_concurrency=max(1, int(raw.get("max_concurrency", 4))),
            push_prefix=str(raw.get("push_prefix", f"agent-{name}/")),
            blocked_commands=list(raw.get("blocked_commands", [])),
            backend=BackendConfig.from_dict(raw.get("backend")),
            prompts=prompts,
            directory=role_dir,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "capability": self.capability,
            "description": self.description,
            "enabled": self.enabled,
            "readonly": self.readonly,
            "can_merge": self.can_merge,
            "can_self_review": self.can_self_review,
            "max_concurrency": self.max_concurrency,
            "push_prefix": self.push_prefix,
            "blocked_commands": self.blocked_commands,
            "backend": self.backend.to_dict(),
            "prompt_sections": sorted(self.prompts.keys()),
        }

    def render_system_prompt(self, memory_context: str = "") -> str:
        parts = [f"# Role: {self.title} ({self.name})", f"Capability: {self.capability}"]
        if self.readonly:
            parts.append(
                "CONSTRAINT: You are strictly READ-ONLY. Never modify files, never push code, "
                "and report any findings as structured `<!-- guild-gap: {...} -->` entries."
            )
        for key in ("scope", "communication", "delivery", "rubric"):
            text = self.prompts.get(key)
            if text:
                parts.append(f"## {key.title()}\n{text}")
        if memory_context.strip():
            parts.append(f"## Guild Memory\n{memory_context.strip()}")
        return "\n\n".join(parts)


@dataclass
class GuildConfig:
    """Top-level configuration for a standalone Agent Guild workspace."""

    workspace: Path
    name: str = "agent-guild"
    pipeline: list[str] = field(default_factory=lambda: list(DEFAULT_PIPELINE))
    pass_threshold: int = 85
    p2_pass_threshold: int = 80
    min_critical_dim: int = 15
    max_rounds_safety_cap: int = 10
    require_cross_vendor_warning: bool = True
    memory_max_lines: int = 250
    playbook_max_rules: int = 40
    allowed_actors: list[str] = field(default_factory=list)
    roles: dict[str, RoleConfig] = field(default_factory=dict)

    @property
    def state_dir(self) -> Path:
        return self.workspace / "state"

    @property
    def db_path(self) -> Path:
        return self.state_dir / "guild.sqlite"

    @property
    def gaps_dir(self) -> Path:
        return self.state_dir / "gaps"

    @property
    def scores_path(self) -> Path:
        return self.state_dir / "scores.jsonl"

    @property
    def work_dir(self) -> Path:
        return self.state_dir / "work"

    @property
    def memory_dir(self) -> Path:
        return self.workspace / "memory"

    @property
    def roles_dir(self) -> Path:
        return self.workspace / "roles"

    @classmethod
    def load(cls, workspace: Path) -> "GuildConfig":
        ws = workspace.resolve()
        cfg_file = ws / "guild.json"
        raw: dict[str, Any] = {}
        if cfg_file.is_file():
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        roles: dict[str, RoleConfig] = {}
        roles_dir = ws / "roles"
        if roles_dir.is_dir():
            for child in sorted(roles_dir.iterdir()):
                if child.is_dir() and (child / "role.json").is_file():
                    role = RoleConfig.load(child)
                    roles[role.name] = role
        # Apply optional backend overrides from guild.json
        overrides = raw.get("role_overrides", {})
        for rname, patch in overrides.items():
            if rname in roles and isinstance(patch, dict):
                role = roles[rname]
                if "enabled" in patch:
                    role.enabled = bool(patch["enabled"])
                if "backend" in patch and isinstance(patch["backend"], dict):
                    merged = {**role.backend.to_dict(), **patch["backend"]}
                    role.backend = BackendConfig.from_dict(merged)
                if "max_concurrency" in patch:
                    role.max_concurrency = max(1, int(patch["max_concurrency"]))
        pipeline = list(raw.get("pipeline") or DEFAULT_PIPELINE)
        return cls(
            workspace=ws,
            name=str(raw.get("name", "agent-guild")),
            pipeline=pipeline,
            pass_threshold=int(raw.get("pass_threshold", 85)),
            p2_pass_threshold=int(raw.get("p2_pass_threshold", 80)),
            min_critical_dim=int(raw.get("min_critical_dim", 15)),
            max_rounds_safety_cap=max(1, int(raw.get("max_rounds_safety_cap", 10))),
            require_cross_vendor_warning=bool(raw.get("require_cross_vendor_warning", True)),
            memory_max_lines=int(raw.get("memory_max_lines", 250)),
            playbook_max_rules=int(raw.get("playbook_max_rules", 40)),
            allowed_actors=list(raw.get("allowed_actors", [])),
            roles=roles,
        )

    def save(self) -> None:
        self.workspace.mkdir(parents=True, exist_ok=True)
        payload = {
            "name": self.name,
            "pipeline": self.pipeline,
            "pass_threshold": self.pass_threshold,
            "p2_pass_threshold": self.p2_pass_threshold,
            "min_critical_dim": self.min_critical_dim,
            "max_rounds_safety_cap": self.max_rounds_safety_cap,
            "require_cross_vendor_warning": self.require_cross_vendor_warning,
            "memory_max_lines": self.memory_max_lines,
            "playbook_max_rules": self.playbook_max_rules,
            "allowed_actors": self.allowed_actors,
        }
        (self.workspace / "guild.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def ensure_layout(self) -> None:
        for d in (self.state_dir, self.gaps_dir, self.work_dir, self.memory_dir, self.roles_dir):
            d.mkdir(parents=True, exist_ok=True)

    def active_pipeline(self) -> list[RoleConfig]:
        ordered: list[RoleConfig] = []
        for name in self.pipeline:
            role = self.roles.get(name)
            if role and role.enabled:
                ordered.append(role)
        return ordered

    def cross_vendor_status(self) -> dict[str, Any]:
        builder = self.roles.get("builder")
        judge = self.roles.get("judge")
        if not builder or not judge:
            return {"checked": False, "cross_vendor": False, "reason": "missing builder or judge"}
        same = builder.backend.vendor.lower() == judge.backend.vendor.lower()
        return {
            "checked": True,
            "cross_vendor": not same,
            "builder_vendor": builder.backend.vendor,
            "builder_model": builder.backend.model,
            "judge_vendor": judge.backend.vendor,
            "judge_model": judge.backend.model,
        }


def _infer_vendor(kind: str, model: str) -> str:
    lower = f"{kind} {model}".lower()
    if "claude" in lower or "anthropic" in lower:
        return "anthropic"
    if "gemini" in lower or "google" in lower:
        return "google"
    if "gpt" in lower or "codex" in lower or "o1" in lower or "o3" in lower or "openai" in lower:
        return "openai"
    if "deepseek" in lower or "dsh" in lower:
        return "deepseek"
    return kind


def default_roles_source_dir() -> Path | None:
    """Locate bundled default roles directory in the repository checkout, or None when installed as a wheel."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "roles",  # repo layout: src/agent_guild/config.py -> roles/
        here.parent / "default_roles",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def init_workspace(
    workspace: Path,
    *,
    name: str = "agent-guild",
    include_planner: bool = False,
    overwrite_roles: bool = False,
) -> GuildConfig:
    """Bootstrap a standalone Agent Guild workspace with built-in roles and memory files."""
    from .defaults import write_builtin_roles

    ws = workspace.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    src_roles = default_roles_source_dir()
    dst_roles = ws / "roles"
    dst_roles.mkdir(parents=True, exist_ok=True)
    if src_roles is not None:
        for role_dir in sorted(src_roles.iterdir()):
            if not role_dir.is_dir() or not (role_dir / "role.json").is_file():
                continue
            target = dst_roles / role_dir.name
            if target.exists() and not overwrite_roles:
                continue
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(role_dir, target)
    else:
        write_builtin_roles(dst_roles, overwrite=overwrite_roles)

    pipeline = ["planner", "builder", "scout", "judge"] if include_planner else list(DEFAULT_PIPELINE)
    cfg = GuildConfig.load(ws)
    cfg.name = name
    cfg.pipeline = pipeline
    cfg.ensure_layout()
    cfg.save()
    return GuildConfig.load(ws)


def scaffold_custom_role(
    workspace: Path,
    role_name: str,
    *,
    capability: str = "custom",
    title: str | None = None,
    readonly: bool = False,
    backend_kind: str = "mock",
    model: str = "mock-model",
) -> RoleConfig:
    """Create a new custom agent role under `<workspace>/roles/<role_name>/`."""
    clean = role_name.strip().lower()
    if not clean or not all(c.isalnum() or c in "-_" for c in clean):
        raise ValueError(f"Invalid role name {role_name!r}: use letters, digits, '-' or '_'")
    if capability not in VALID_CAPABILITIES:
        raise ValueError(f"Invalid capability {capability!r}: choose from {VALID_CAPABILITIES}")
    role_dir = workspace.resolve() / "roles" / clean
    role_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": clean,
        "title": title or clean.replace("-", " ").replace("_", " ").title(),
        "capability": capability,
        "description": f"Custom {capability} agent role ({clean}).",
        "enabled": True,
        "readonly": readonly,
        "can_merge": False,
        "can_self_review": False,
        "max_concurrency": 4,
        "push_prefix": "__readonly__/" if readonly else f"agent-{clean}/",
        "blocked_commands": ["rm -rf /", "git push --force"] if readonly else [],
        "backend": {
            "kind": backend_kind,
            "model": model,
            "vendor": _infer_vendor(backend_kind, model),
            "timeout_sec": 300,
        },
    }
    (role_dir / "role.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (role_dir / "scope.md").write_text(
        f"You are the `{clean}` agent ({capability}). Stay strictly within your declared scope.\n",
        encoding="utf-8",
    )
    (role_dir / "communication.md").write_text(
        "Lead with the conclusion. Never send empty acknowledgements or trigger ping-pong loops.\n",
        encoding="utf-8",
    )
    (role_dir / "delivery.md").write_text(
        "Verify outputs with concrete evidence before reporting ready. Never expose secrets.\n",
        encoding="utf-8",
    )
    return RoleConfig.load(role_dir)
