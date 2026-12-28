"""Bounded guild memory (`MEMORY.md`, `playbook.md`, `CHANGELOG.md`) and nightly dreaming."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

from .gaps import GapLedger
from .rubric import ScoreLedger
from .store import GuildStore

RULE_LINE_RE = re.compile(r"^\s*\d+\.\s+\S+")


class MemoryManager:
    """Manages length-capped Markdown memory so agent instructions stay crisp and high-signal."""

    def __init__(
        self,
        memory_dir: Path,
        *,
        max_memory_lines: int = 250,
        max_playbook_rules: int = 40,
    ) -> None:
        self.memory_dir = memory_dir
        self.max_memory_lines = max_memory_lines
        self.max_playbook_rules = max_playbook_rules
        self.memory_file = memory_dir / "MEMORY.md"
        self.playbook_file = memory_dir / "playbook.md"
        self.changelog_file = memory_dir / "CHANGELOG.md"
        self.ensure_files()

    def ensure_files(self) -> None:
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        if not self.memory_file.is_file():
            self.memory_file.write_text(
                "# Guild Memory (MEMORY.md)\n\n"
                f"> Capped at {self.max_memory_lines} lines. Record only reusable facts, owner preferences, and dated evidence.\n\n"
                "## Lessons & Preferences\n",
                encoding="utf-8",
            )
        if not self.playbook_file.is_file():
            self.playbook_file.write_text(
                "# Guild Playbook (playbook.md)\n\n"
                f"> Capped at {self.max_playbook_rules} numbered rules. Read before starting work and before delivery.\n\n"
                "1. Read MEMORY.md and playbook.md before starting a ticket.\n"
                "2. Verify every deliverable directly before claiming ready; never treat merge as deployed.\n"
                "3. Never review or merge your own PR; hand off to an independent reviewer.\n"
                "4. Stop rework loops when score fails to improve or a human decision is required.\n"
                "5. Keep secrets, credentials, and private paths out of all reports and repositories.\n",
                encoding="utf-8",
            )
        if not self.changelog_file.is_file():
            self.changelog_file.write_text(
                "# Memory Changelog (CHANGELOG.md)\n\n"
                "> Append-only log of nightly dreaming updates and rubric calibrations.\n\n",
                encoding="utf-8",
            )

    def read_context(self, *, max_chars: int = 6000) -> str:
        mem = self.memory_file.read_text(encoding="utf-8")
        pb = self.playbook_file.read_text(encoding="utf-8")
        combined = f"### MEMORY.md\n{mem.strip()}\n\n### playbook.md\n{pb.strip()}"
        return combined[:max_chars]

    def check_bounds(self) -> dict[str, Any]:
        mem_lines = self.memory_file.read_text(encoding="utf-8").splitlines()
        pb_lines = self.playbook_file.read_text(encoding="utf-8").splitlines()
        rule_count = sum(1 for line in pb_lines if RULE_LINE_RE.match(line))
        ok = len(mem_lines) <= self.max_memory_lines and rule_count <= self.max_playbook_rules
        return {
            "ok": ok,
            "memory_lines": len(mem_lines),
            "memory_max_lines": self.max_memory_lines,
            "playbook_rules": rule_count,
            "playbook_max_rules": self.max_playbook_rules,
        }

    def append_memory_entry(self, entry: str, *, reason: str = "nightly dream") -> dict[str, Any]:
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        line = f"- [{today}] {entry.strip()}"
        lines = self.memory_file.read_text(encoding="utf-8").splitlines()
        if line in lines:
            return {"added": False, "reason": "duplicate", **self.check_bounds()}
        lines.append(line)
        # Trim oldest bullet entries if line cap exceeded
        while len(lines) > self.max_memory_lines:
            bullet_idx = next((i for i, ln in enumerate(lines) if ln.startswith("- [")), None)
            if bullet_idx is None:
                break
            lines.pop(bullet_idx)
        self.memory_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._log_change(f"Added memory entry ({reason}): {entry.strip()}")
        return {"added": True, **self.check_bounds()}

    def add_playbook_rule(self, rule_text: str, *, reason: str = "nightly dream") -> dict[str, Any]:
        clean = rule_text.strip()
        lines = self.playbook_file.read_text(encoding="utf-8").splitlines()
        existing_rules = [ln for ln in lines if RULE_LINE_RE.match(ln)]
        if any(clean.lower() in ln.lower() for ln in existing_rules):
            return {"added": False, "reason": "duplicate", **self.check_bounds()}
        if len(existing_rules) >= self.max_playbook_rules:
            return {"added": False, "reason": "playbook_rule_cap_reached", **self.check_bounds()}
        next_num = len(existing_rules) + 1
        lines.append(f"{next_num}. {clean}")
        self.playbook_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._log_change(f"Added playbook rule #{next_num} ({reason}): {clean}")
        return {"added": True, "rule_number": next_num, **self.check_bounds()}

    def _log_change(self, note: str) -> None:
        ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.changelog_file.open("a", encoding="utf-8") as fh:
            fh.write(f"- `{ts}` {note}\n")


def build_daily_digest(
    *,
    store: GuildStore,
    scores: ScoreLedger,
    gaps: GapLedger,
    hours: int = 24,
) -> dict[str, Any]:
    """Assemble factual digest of recent tickets, scores, and gaps for nightly dreaming."""
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    tickets = store.list_tickets(limit=200)
    recent_tickets = []
    for t in tickets:
        try:
            ts = dt.datetime.fromisoformat(t.updated_at.replace("Z", "+00:00"))
        except ValueError:
            continue
        if ts >= cutoff:
            recent_tickets.append(t)

    open_gaps, corrupt = gaps.list(status="open")
    stats_7d = scores.stats(days=7)
    score_rows = scores.read_all()
    recent_scores = []
    for r in score_rows:
        try:
            ts = dt.datetime.fromisoformat(str(r["at"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if ts >= cutoff:
            recent_scores.append(r)

    weakest_dim = None
    if stats_7d.get("by_dimension"):
        weakest_dim = min(stats_7d["by_dimension"].items(), key=lambda kv: kv[1])

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_hours": hours,
        "tickets_total": len(recent_tickets),
        "tickets_by_status": _count_by([t.status for t in recent_tickets]),
        "reviews_24h": len(recent_scores),
        "stats_7d": stats_7d,
        "weakest_dimension": {"name": weakest_dim[0], "avg": weakest_dim[1]} if weakest_dim else None,
        "open_gaps": {
            "P0": sum(1 for g in open_gaps if g.get("severity") == "P0"),
            "P1": sum(1 for g in open_gaps if g.get("severity") == "P1"),
            "P2": sum(1 for g in open_gaps if g.get("severity") == "P2"),
            "corrupt": len(corrupt),
        },
        "top_open_gaps": [
            {"id": g["id"], "severity": g["severity"], "title": g["title"], "occurrences": g.get("occurrences", 1)}
            for g in sorted(open_gaps, key=lambda x: (x["severity"], -int(x.get("occurrences", 1))))[:5]
        ],
    }


def run_dream_cycle(
    *,
    memory: MemoryManager,
    store: GuildStore,
    scores: ScoreLedger,
    gaps: GapLedger,
    hours: int = 24,
) -> dict[str, Any]:
    """Run deterministic co-evolution reflection + calibration pass on bounded memory.

    Never touches code or live services — only reads factual ledgers and updates `memory/`.
    """
    digest = build_daily_digest(store=store, scores=scores, gaps=gaps, hours=hours)
    updates: list[dict[str, Any]] = []

    weak = digest.get("weakest_dimension")
    if weak and float(weak["avg"]) < 17.0:
        updates.append(
            memory.append_memory_entry(
                f"7d weakest rubric dimension is `{weak['name']}` (avg {weak['avg']}/20 across {digest['stats_7d']['count']} reviews); prioritize pre-delivery self-checks on this dimension.",
                reason="builder-dream",
            )
        )

    for g in digest["top_open_gaps"]:
        if int(g.get("occurrences", 1)) >= 2:
            updates.append(
                memory.append_memory_entry(
                    f"Recurring {g['severity']} gap {g['id']} (seen {g['occurrences']}x): {g['title']}",
                    reason="judge-calibration",
                )
            )

    summary_line = (
        f"Dream reflection ({hours}h): {digest['tickets_total']} tickets, "
        f"{digest['reviews_24h']} reviews, open gaps P0={digest['open_gaps']['P0']} "
        f"P1={digest['open_gaps']['P1']} P2={digest['open_gaps']['P2']}."
    )
    memory._log_change(summary_line)
    bounds = memory.check_bounds()
    store.record_event("dream_completed", "dreamer", {"summary": summary_line, "bounds": bounds})
    return {
        "ok": bounds["ok"],
        "summary": summary_line,
        "digest": digest,
        "updates": updates,
        "bounds": bounds,
    }


def _count_by(values: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return counts
