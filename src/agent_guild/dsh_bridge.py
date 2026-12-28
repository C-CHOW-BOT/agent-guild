"""Optional bridge adapter connecting Agent Guild stop-rules with DeepSeek Harness (`dsh-superagent`).

Use this only if you run separate `dsh-superagent` HTTP instances and want an external cron bridge
with proper stop-rule handling (pass / score-no-improvement / needs-human / empty must_fix guard).
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

from .rubric import ReviewVerdict, ScoreLedger, evaluate_stop_rules


def call_dsh_api(base_url: str, method: str, path: str, *, body: dict[str, Any] | None = None, token: str = "") -> dict[str, Any]:
    headers = {"x-orchestrator-request": "1", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base_url.rstrip('/')}/orchestrator/api/{path.lstrip('/')}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else {}


def process_verdict_file(
    verdict_file: Path,
    *,
    ticket_id: str,
    round_num: int,
    previous_score: int | None,
    scores: ScoreLedger,
    min_age_sec: float = 5.0,
) -> dict[str, Any] | None:
    """Evaluate a completed JSON verdict file produced by an external DSH reviewer instance."""
    if not verdict_file.is_file():
        return None
    if time.time() - verdict_file.stat().st_mtime < min_age_sec:
        return None
    raw = json.loads(verdict_file.read_text(encoding="utf-8"))
    verdict = ReviewVerdict.from_dict(raw)
    decision = evaluate_stop_rules(verdict, previous_score=previous_score, round_num=round_num)
    scores.append(ticket_id=ticket_id, round_num=round_num, outcome=decision.outcome, verdict=verdict)
    return {
        "ticket_id": ticket_id,
        "round": round_num,
        "score": verdict.total,
        "outcome": decision.outcome,
        "reason": decision.reason,
        "should_rework": decision.should_rework,
        "must_fix": verdict.must_fix,
    }
