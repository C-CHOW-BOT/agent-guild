"""Fallback built-in role templates used when installed as a wheel outside the source checkout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BUILTIN_ROLES: dict[str, dict[str, Any]] = {
    "builder": {
        "role.json": {
            "name": "builder",
            "title": "Builder Agent",
            "capability": "build",
            "description": "Investigates tasks, writes code in isolated workspaces, opens PRs, and fixes review feedback. Never reviews or merges its own PR.",
            "enabled": True,
            "readonly": False,
            "can_merge": False,
            "can_self_review": False,
            "max_concurrency": 8,
            "push_prefix": "agent-builder/",
            "blocked_commands": [],
            "backend": {"kind": "mock", "model": "gemini-pro", "vendor": "google", "timeout_sec": 300},
        },
        "scope.md": "You are the Builder agent: investigate issues, write code, add tests, open pull requests, and never review or merge your own PR.\n",
        "communication.md": "Lead with the conclusion. Never send empty acknowledgements to other agents.\n",
        "delivery.md": "Verify all requested scope with reproducible evidence and zero leaked credentials before reporting ready.\n",
    },
    "judge": {
        "role.json": {
            "name": "judge",
            "title": "Independent Judge Agent",
            "capability": "review",
            "description": "Independent cross-vendor reviewer. Scores deliverables on a 5-dimension 100-point rubric, vetoes P0/P1 issues, and halts unproductive rework loops.",
            "enabled": True,
            "readonly": True,
            "can_merge": True,
            "can_self_review": False,
            "max_concurrency": 6,
            "push_prefix": "agent-judge/",
            "blocked_commands": [],
            "backend": {"kind": "mock", "model": "claude-opus", "vendor": "anthropic", "timeout_sec": 300},
        },
        "scope.md": "You are the independent Judge agent. Inspect files and outputs directly; never edit code for Builder.\n",
        "communication.md": "Report score, dimensions, and concrete actionable fixes only.\n",
        "delivery.md": "Return structured JSON review verdict with dimensions, total, verdict, findings, must_fix, needs_human_decision, and checks_run.\n",
        "rubric.md": "# 5-Dimension Rubric\nCoverage, Evidence, Efficiency, Safety, Clarity (20 pts each). Any P0/P1 vetoes passage.\n",
    },
    "scout": {
        "role.json": {
            "name": "scout",
            "title": "Read-Only Scout Agent",
            "capability": "audit",
            "description": "Read-only patrol, researcher, and pre-review auditor. Emits structured guild-gap markers without modifying files.",
            "enabled": True,
            "readonly": True,
            "can_merge": False,
            "can_self_review": False,
            "max_concurrency": 4,
            "push_prefix": "__scout-readonly-no-push__/",
            "blocked_commands": ["rm", "mv", "tee", "chmod", "chown", "dd", "truncate"],
            "backend": {"kind": "mock", "model": "gemini-flash", "vendor": "google", "timeout_sec": 240},
        },
        "scope.md": "You are the strictly READ-ONLY Scout agent. Never modify files or push branches; emit defects as `<!-- guild-gap: {...} -->`.\n",
        "communication.md": "Report factual findings concisely with paths and reproducible commands.\n",
        "delivery.md": "Summarize inspections and emit structured `<!-- guild-gap: {...} -->` entries for every defect.\n",
    },
    "planner": {
        "role.json": {
            "name": "planner",
            "title": "Planner Agent",
            "capability": "plan",
            "description": "Optional 4th agent role: breaks ambiguous requests into acceptance criteria before Builder starts.",
            "enabled": True,
            "readonly": True,
            "can_merge": False,
            "can_self_review": False,
            "max_concurrency": 4,
            "push_prefix": "__planner-readonly__/",
            "blocked_commands": ["rm", "mv", "tee"],
            "backend": {"kind": "mock", "model": "gpt-4o", "vendor": "openai", "timeout_sec": 180},
        },
        "scope.md": "You are the Planner agent. Extract explicit requirements and measurable acceptance criteria before coding starts.\n",
        "communication.md": "Keep plans concise and testable.\n",
        "delivery.md": "Output a short numbered plan with verifiable acceptance criteria.\n",
    },
}


def write_builtin_roles(dst_roles: Path, *, overwrite: bool = False) -> None:
    dst_roles.mkdir(parents=True, exist_ok=True)
    for role_name, files in BUILTIN_ROLES.items():
        rdir = dst_roles / role_name
        if rdir.exists() and not overwrite:
            continue
        rdir.mkdir(parents=True, exist_ok=True)
        for fname, content in files.items():
            path = rdir / fname
            if isinstance(content, dict):
                path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            else:
                path.write_text(str(content), encoding="utf-8")
