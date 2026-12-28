"""5-dimension review rubric, rework stop-condition logic, and score ledger."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DIMENSIONS = ("coverage", "evidence", "efficiency", "safety", "clarity")
CRITICAL_DIMENSIONS = ("coverage", "evidence", "safety")


@dataclass
class Finding:
    severity: str  # P0 | P1 | P2
    title: str
    evidence: str = ""
    fix_hint: str = ""
    target: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "title": self.title,
            "evidence": self.evidence,
            "fix_hint": self.fix_hint,
            "target": self.target,
        }


@dataclass
class ReviewVerdict:
    dimensions: dict[str, int]
    total: int
    verdict: str  # pass | rework
    summary: str = ""
    findings: list[Finding] = field(default_factory=list)
    must_fix: list[str] = field(default_factory=list)
    resolved_gaps: list[str] = field(default_factory=list)
    needs_human_decision: bool = False
    checks_run: list[str] = field(default_factory=list)
    review_model: str = ""
    review_vendor: str = ""
    cross_vendor: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, review_model: str = "", review_vendor: str = "", cross_vendor: bool = False) -> "ReviewVerdict":
        dims_raw = raw.get("dimensions") or {}
        dims: dict[str, int] = {}
        for d in DIMENSIONS:
            if d in dims_raw:
                dims[d] = max(0, min(20, int(dims_raw[d])))
        if len(dims) == len(DIMENSIONS):
            computed_total = sum(dims.values())
        else:
            computed_total = max(0, min(100, int(raw.get("total", 0))))
            if not dims:
                per = computed_total // 5
                rem = computed_total - per * 5
                for i, d in enumerate(DIMENSIONS):
                    dims[d] = per + (1 if i < rem else 0)

        findings: list[Finding] = []
        for item in raw.get("findings") or []:
            if isinstance(item, dict):
                sev = str(item.get("severity", "P2")).upper()
                if sev not in ("P0", "P1", "P2"):
                    sev = "P2"
                findings.append(
                    Finding(
                        severity=sev,
                        title=str(item.get("title", "")).strip(),
                        evidence=str(item.get("evidence", "")).strip(),
                        fix_hint=str(item.get("fix_hint", "")).strip(),
                        target=str(item.get("target", "")).strip(),
                    )
                )

        must_fix = [str(x).strip() for x in (raw.get("must_fix") or []) if str(x).strip()]
        for f in findings:
            if f.severity in ("P0", "P1"):
                desc = f"[{f.severity}] {f.title}" + (f" -> {f.fix_hint}" if f.fix_hint else "")
                if desc not in must_fix and f.title not in must_fix:
                    must_fix.append(desc)

        verdict = str(raw.get("verdict", "rework")).strip().lower()
        if verdict not in ("pass", "rework"):
            verdict = "rework"

        resolved_gaps = [
            str(g).strip().upper()
            for g in (raw.get("resolved_gaps") or [])
            if str(g).strip().upper().startswith("GAP-")
        ]

        return cls(
            dimensions=dims,
            total=computed_total,
            verdict=verdict,
            summary=str(raw.get("summary", "")).strip(),
            findings=findings,
            must_fix=must_fix,
            resolved_gaps=resolved_gaps,
            needs_human_decision=bool(raw.get("needs_human_decision", False)),
            checks_run=[str(c) for c in (raw.get("checks_run") or [])],
            review_model=review_model or str(raw.get("review_model", "")),
            review_vendor=review_vendor or str(raw.get("review_vendor", "")),
            cross_vendor=cross_vendor or bool(raw.get("cross_vendor", False)),
        )

    def blocking_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity in ("P0", "P1")]

    def p2_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "P2"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimensions": self.dimensions,
            "total": self.total,
            "verdict": self.verdict,
            "summary": self.summary,
            "findings": [f.to_dict() for f in self.findings],
            "must_fix": self.must_fix,
            "resolved_gaps": self.resolved_gaps,
            "needs_human_decision": self.needs_human_decision,
            "checks_run": self.checks_run,
            "review_model": self.review_model,
            "review_vendor": self.review_vendor,
            "cross_vendor": self.cross_vendor,
        }


@dataclass
class StopDecision:
    """Decision from the co-evolution rework state machine."""

    outcome: str  # passed | reworking | needs_human | stopped_no_improvement
    reason: str
    passed: bool
    should_rework: bool


def evaluate_stop_rules(
    verdict: ReviewVerdict,
    *,
    previous_score: int | None,
    round_num: int,
    pass_threshold: int = 85,
    p2_pass_threshold: int = 80,
    min_critical_dim: int = 15,
    max_rounds_safety_cap: int = 10,
) -> StopDecision:
    """Evaluate 5-dimension rubric + unbounded-round stop conditions.

    Rules:
    1. Any P0 or P1 finding vetoes passage regardless of score.
    2. Without P0/P1:
       - Pass if `total >= pass_threshold` and no blocking `must_fix`.
       - Also pass with P2-only warnings if `total >= p2_pass_threshold`, no `must_fix`,
         and every critical dimension (`coverage`, `evidence`, `safety`) >= `min_critical_dim`.
    3. Otherwise stop if:
       - `needs_human_decision` is True -> `needs_human`.
       - No actionable `must_fix` items were provided -> `needs_human` (never dispatch empty rework!).
       - `previous_score is not None and verdict.total <= previous_score` -> `stopped_no_improvement`.
       - `round_num >= max_rounds_safety_cap` -> `needs_human`.
    4. Otherwise continue to `reworking`.
    """
    has_blocking = len(verdict.blocking_findings()) > 0
    critical_ok = all(verdict.dimensions.get(d, 0) >= min_critical_dim for d in CRITICAL_DIMENSIONS)

    if not has_blocking and not verdict.must_fix:
        if verdict.verdict == "pass" and verdict.total >= pass_threshold:
            return StopDecision(
                outcome="passed",
                reason=f"Passed with {verdict.total}/100 (>= {pass_threshold}) and zero P0/P1 issues.",
                passed=True,
                should_rework=False,
            )
        if (
            verdict.verdict == "pass"
            and verdict.total >= p2_pass_threshold
            and critical_ok
            and len(verdict.p2_findings()) >= 0
        ):
            return StopDecision(
                outcome="passed",
                reason=(
                    f"Passed with P2-only findings ({verdict.total}/100 >= {p2_pass_threshold}, "
                    f"critical dims >= {min_critical_dim})."
                ),
                passed=True,
                should_rework=False,
            )

    if verdict.needs_human_decision:
        return StopDecision(
            outcome="needs_human",
            reason="Reviewer flagged remaining issues as requiring a human decision.",
            passed=False,
            should_rework=False,
        )

    if not verdict.must_fix:
        return StopDecision(
            outcome="needs_human",
            reason="Review did not pass, but produced no actionable must_fix items; escalating to human instead of dispatching empty rework.",
            passed=False,
            should_rework=False,
        )

    if previous_score is not None and verdict.total <= previous_score:
        return StopDecision(
            outcome="stopped_no_improvement",
            reason=f"Score did not improve ({previous_score} -> {verdict.total}); halting rework loop.",
            passed=False,
            should_rework=False,
        )

    if round_num >= max_rounds_safety_cap:
        return StopDecision(
            outcome="needs_human",
            reason=f"Reached safety cap ({max_rounds_safety_cap} rounds); escalating to human.",
            passed=False,
            should_rework=False,
        )

    return StopDecision(
        outcome="reworking",
        reason=f"Round {round_num} scored {verdict.total}/100 with {len(verdict.must_fix)} actionable fix item(s).",
        passed=False,
        should_rework=True,
    )


class ScoreLedger:
    """Append-only JSONL review score ledger with rolling window statistics."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(
        self,
        *,
        ticket_id: str,
        round_num: int,
        outcome: str,
        verdict: ReviewVerdict,
    ) -> dict[str, Any]:
        entry = {
            "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ticket_id": ticket_id,
            "round": round_num,
            "outcome": outcome,
            "total": verdict.total,
            "dimensions": verdict.dimensions,
            "verdict": verdict.verdict,
            "blocking_count": len(verdict.blocking_findings()),
            "p2_count": len(verdict.p2_findings()),
            "must_fix_count": len(verdict.must_fix),
            "needs_human_decision": verdict.needs_human_decision,
            "review_model": verdict.review_model,
            "review_vendor": verdict.review_vendor,
            "cross_vendor": verdict.cross_vendor,
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        entries: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries

    def stats(self, *, days: int = 7) -> dict[str, Any]:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
        rows = self.read_all()
        recent: list[dict[str, Any]] = []
        for r in rows:
            try:
                ts = dt.datetime.fromisoformat(str(r["at"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            if ts >= cutoff:
                recent.append(r)

        if not recent:
            return {
                "window_days": days,
                "count": 0,
                "passed": 0,
                "reworking": 0,
                "escalated": 0,
                "avg_score": None,
                "cross_vendor_ratio": None,
                "by_dimension": {},
            }

        totals = [int(r.get("total", 0)) for r in recent]
        dim_avgs: dict[str, float] = {}
        for d in DIMENSIONS:
            vals = [int(r["dimensions"][d]) for r in recent if isinstance(r.get("dimensions"), dict) and d in r["dimensions"]]
            if vals:
                dim_avgs[d] = round(sum(vals) / len(vals), 2)
        cross = sum(1 for r in recent if r.get("cross_vendor"))
        return {
            "window_days": days,
            "count": len(recent),
            "passed": sum(1 for r in recent if r.get("outcome") == "passed"),
            "reworking": sum(1 for r in recent if r.get("outcome") == "reworking"),
            "escalated": sum(1 for r in recent if r.get("outcome") in ("needs_human", "stopped_no_improvement")),
            "avg_score": round(sum(totals) / len(totals), 2),
            "cross_vendor_ratio": round(cross / len(recent), 3),
            "by_dimension": dim_avgs,
        }
