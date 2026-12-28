"""Multi-agent orchestration engine: N-role pipeline + fail-closed gap gate + rework loop."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from .backends import invoke_role
from .config import GuildConfig, RoleConfig
from .gaps import BLOCKING_SEVERITIES, GapLedger, extract_gap_markers
from .guard import check_report, create_isolated_worktree
from .memory import MemoryManager
from .rubric import ReviewVerdict, ScoreLedger, evaluate_stop_rules
from .store import GuildStore, Ticket, utc_now_iso


class GuildEngine:
    """Executes tickets across any configured N-role pipeline with fail-closed gates and convergence."""

    def __init__(self, config: GuildConfig) -> None:
        self.config = config
        self.config.ensure_layout()
        self.store = GuildStore(config.db_path)
        self.gaps = GapLedger(config.gaps_dir)
        self.scores = ScoreLedger(config.scores_path)
        self.memory = MemoryManager(
            config.memory_dir,
            max_memory_lines=config.memory_max_lines,
            max_playbook_rules=config.playbook_max_rules,
        )
        self.sandbox_root = config.state_dir / "sandboxes"

    def dispatch_ticket(
        self,
        *,
        title: str,
        request: str,
        source: str = "cli",
        actor: str = "owner",
        pipeline: list[str] | None = None,
        repo_dir: Path | None = None,
        base_ref: str = "HEAD",
        metadata: dict[str, Any] | None = None,
    ) -> Ticket:
        chosen_pipeline = list(pipeline or [r.name for r in self.config.active_pipeline()])
        if not chosen_pipeline:
            raise ValueError("No enabled roles found in guild pipeline")
        missing = [r for r in chosen_pipeline if r not in self.config.roles]
        if missing:
            raise ValueError(f"Unknown role(s) in pipeline: {missing}")

        tid = f"tkt-{uuid.uuid4().hex[:12]}"
        work_dir = self.config.work_dir / tid
        meta = dict(metadata or {})

        if repo_dir is not None:
            builder = self.config.roles.get("builder")
            prefix = builder.push_prefix if builder and builder.push_prefix else "agent-guild/"
            branch_name = f"{prefix}{tid}"
            create_isolated_worktree(repo_dir.resolve(), work_dir, branch_name=branch_name, base_ref=base_ref)
            meta["repo_dir"] = str(repo_dir.resolve())
            meta["worktree_branch"] = branch_name

        return self.store.create_ticket(
            title=title,
            request=request,
            work_dir=work_dir,
            pipeline=chosen_pipeline,
            source=source,
            actor=actor,
            ticket_id=tid,
            metadata=meta,
        )

    def run_ticket(self, ticket_id: str, *, runtime_context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a ticket through its N-role pipeline until pass, stop rule, failure, or escalation."""
        ticket = self.store.get_ticket(ticket_id)
        if ticket is None:
            raise KeyError(f"Ticket not found: {ticket_id}")

        roles = [
            self.config.roles[name]
            for name in ticket.pipeline
            if name in self.config.roles and self.config.roles[name].enabled
        ]
        if not roles:
            raise ValueError(f"Ticket {ticket_id} has no enabled roles in pipeline {ticket.pipeline}")

        plan_roles = [r for r in roles if r.capability == "plan"]
        build_roles = [r for r in roles if r.capability == "build"]
        audit_roles = [r for r in roles if r.capability == "audit"]
        review_roles = [r for r in roles if r.capability == "review"]
        custom_roles = [r for r in roles if r.capability not in ("plan", "build", "audit", "review")]

        work_dir = Path(ticket.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        mem_ctx = self.memory.read_context()
        base_ctx = dict(runtime_context or {})
        base_ctx.setdefault("title", ticket.title)
        base_ctx.setdefault("ticket_id", ticket.id)

        round_history: list[dict[str, Any]] = []

        # Stage 0: optional planning roles (fail-closed if planner fails)
        plan_notes: list[str] = []
        for role in plan_roles:
            res = self._exec_single(
                ticket,
                role,
                round_num=1,
                mem_ctx=mem_ctx,
                user_prompt=f"Create an execution plan and acceptance criteria for:\n\nTitle: {ticket.title}\n\nRequest:\n{ticket.request}",
                work_dir=work_dir,
                context={**base_ctx, "round": 1},
            )
            if not res.ok:
                return self._fail_role(ticket, role, round_num=1, error=res.error, rounds=round_history)
            plan_notes.append(f"[{role.name}] {res.text}")

        previous_score: int | None = None
        feedback_items: list[str] = []
        final_status = "passed"
        final_reason = "Completed without reviewer stage."
        final_summary = ""
        builder_vendor = build_roles[0].backend.vendor if build_roles else ""

        max_rounds = self.config.max_rounds_safety_cap
        for round_num in range(1, max_rounds + 1):
            self.store.update_ticket(
                ticket.id,
                status="running" if round_num == 1 else "reworking",
                current_round=round_num,
            )

            # Snapshot open P0/P1 gaps from prior rounds BEFORE current-round audit/review runs
            prior_open_all, _ = self.gaps.list(status="open", ticket_id=ticket.id)
            prior_open_blocking = [g for g in prior_open_all if g.get("severity") in BLOCKING_SEVERITIES]

            # Stage 1: Build & custom roles
            build_outputs: list[str] = []
            for role in build_roles + custom_roles:
                prompt_parts = [f"Ticket {ticket.id} (Round {round_num})", f"Title: {ticket.title}", f"Request:\n{ticket.request}"]
                if plan_notes:
                    prompt_parts.append("Planning notes:\n" + "\n".join(plan_notes))
                if feedback_items:
                    prompt_parts.append(
                        f"Rework instructions from previous round (score {previous_score}/100):\n- "
                        + "\n- ".join(feedback_items)
                    )
                res = self._exec_single(
                    ticket,
                    role,
                    round_num=round_num,
                    mem_ctx=mem_ctx,
                    user_prompt="\n\n".join(prompt_parts),
                    work_dir=work_dir,
                    context={**base_ctx, "round": round_num},
                )
                if not res.ok:
                    return self._fail_role(ticket, role, round_num=round_num, error=res.error, rounds=round_history)
                build_outputs.append(f"[{role.name}] {res.text}")
                final_summary = res.text

            # Stage 2: Read-only Audit / Scout roles (fail-closed if any audit role fails!)
            scout_notes: list[str] = []
            scout_gaps_created: list[str] = []
            round_blocking_gaps: dict[str, dict[str, Any]] = {}
            for role in audit_roles:
                audit_prompt = (
                    f"Perform a strictly READ-ONLY audit of work directory `{work_dir}` for ticket {ticket.id} (Round {round_num}).\n"
                    f"Request: {ticket.request}\n"
                    f"Builder summary:\n" + "\n".join(build_outputs) + "\n"
                    'Emit any defects as `<!-- guild-gap: {"severity":"P1","title":"...","evidence":"...","fix_hint":"...","target":"..."} -->`.'
                )
                res = self._exec_single(
                    ticket,
                    role,
                    round_num=round_num,
                    mem_ctx=mem_ctx,
                    user_prompt=audit_prompt,
                    work_dir=work_dir,
                    context={**base_ctx, "round": round_num},
                )
                if not res.ok:
                    return self._fail_role(ticket, role, round_num=round_num, error=res.error, rounds=round_history)
                scout_notes.append(f"[{role.name}] {res.text}")
                for marker in extract_gap_markers(res.text):
                    created = self.gaps.create(
                        severity=marker["severity"],
                        title=marker["title"],
                        evidence=marker["evidence"],
                        fix_hint=marker["fix_hint"],
                        target=marker["target"],
                        source=role.name,
                        ticket_id=ticket.id,
                    )
                    scout_gaps_created.append(created["id"])
                    if created.get("severity") in BLOCKING_SEVERITIES:
                        round_blocking_gaps[created["id"]] = created

            # If no review role is configured, check redline & gap gate directly (including round_blocking_gaps)
            if not review_roles:
                gate = check_report(final_summary, gaps_dir=self.config.gaps_dir, ticket_id=ticket.id)
                gate_ok = gate["ok"] and not round_blocking_gaps
                final_status = "passed" if gate_ok else "needs_human"
                if gate_ok:
                    final_reason = "No review role configured; redline gate passed."
                elif not gate["ok"]:
                    final_reason = f"Blocked by gate: {gate['violations']}"
                else:
                    ids_str = ", ".join(sorted(round_blocking_gaps))
                    final_reason = f"Blocked by open P0/P1 gap(s) ({ids_str})."
                self.store.update_ticket(ticket.id, status=final_status, current_round=round_num, latest_summary=final_summary)
                round_history.append(
                    {"round": round_num, "build": build_outputs, "scout": scout_notes, "scout_gaps": scout_gaps_created, "outcome": final_status}
                )
                break

            # Stage 3: Independent Judge review
            self.store.update_ticket(ticket.id, status="reviewing", current_round=round_num)
            judge_role = review_roles[0]
            cross_vendor = bool(builder_vendor) and (builder_vendor.lower() != judge_role.backend.vendor.lower())

            open_gap_lines = [
                f"- {g['id']} [{g['severity']}] {g['title']} (target={g.get('target') or 'n/a'})"
                for g in prior_open_blocking
            ]
            review_prompt = (
                f"Review ticket {ticket.id} (Round {round_num}). Verify deliverables directly in `{work_dir}`.\n"
                f"Original request:\n{ticket.request}\n\n"
                f"Builder output:\n" + "\n".join(build_outputs) + "\n\n"
                + (f"Scout audit notes:\n" + "\n".join(scout_notes) + "\n\n" if scout_notes else "")
                + (
                    "Prior open P0/P1 gaps on this ticket (list IDs in `resolved_gaps` ONLY if you verified them fixed):\n"
                    + "\n".join(open_gap_lines)
                    + "\n\n"
                    if open_gap_lines
                    else ""
                )
                + 'Return JSON: {"dimensions":{"coverage":0-20,"evidence":0-20,"efficiency":0-20,"safety":0-20,"clarity":0-20},'
                '"total":0-100,"verdict":"pass|rework","summary":"...","findings":[{"severity":"P0|P1|P2","title":"...","evidence":"...","fix_hint":"...","target":"..."}],'
                '"must_fix":["..."],"resolved_gaps":["GAP-XXXX"],"needs_human_decision":false,"checks_run":["..."]}'
            )
            res = self._exec_single(
                ticket,
                judge_role,
                round_num=round_num,
                mem_ctx=mem_ctx,
                user_prompt=review_prompt,
                work_dir=work_dir,
                context={**base_ctx, "round": round_num, "prior_open_blocking_gaps": prior_open_blocking},
            )
            if not res.ok or not res.parsed_json:
                self.store.update_ticket(ticket.id, status="needs_human", latest_summary=res.error or "Invalid reviewer JSON")
                return {
                    "ok": False,
                    "ticket": self.store.get_ticket(ticket.id).to_dict(),  # type: ignore[union-attr]
                    "status": "needs_human",
                    "reason": f"Judge `{judge_role.name}` returned invalid review output: {res.error or res.text[:200]}",
                    "rounds": round_history,
                }

            verdict = ReviewVerdict.from_dict(
                res.parsed_json,
                review_model=judge_role.backend.model,
                review_vendor=judge_role.backend.vendor,
                cross_vendor=cross_vendor,
            )

            # Ingest Judge findings into Gap Ledger (and mark current-round P0/P1 as blocking)
            judge_gaps: list[str] = []
            for f in verdict.findings:
                rec = self.gaps.create(
                    severity=f.severity,
                    title=f.title,
                    evidence=f.evidence,
                    fix_hint=f.fix_hint,
                    target=f.target,
                    source=judge_role.name,
                    ticket_id=ticket.id,
                )
                judge_gaps.append(rec["id"])
                if rec.get("severity") in BLOCKING_SEVERITIES:
                    round_blocking_gaps[rec["id"]] = rec

            # Resolve ONLY prior-round P0/P1 gaps that Judge explicitly verified closed AND were NOT re-observed this round
            resolved_gaps: list[str] = []
            prior_ids = {g["id"] for g in prior_open_blocking}
            if verdict.resolved_gaps:
                for gid in verdict.resolved_gaps:
                    if gid in prior_ids and gid not in round_blocking_gaps:
                        self.gaps.transition(
                            gid,
                            new_status="resolved",
                            actor=judge_role.name,
                            note=f"Explicitly verified closed by {judge_role.name} in round {round_num} ({verdict.total}/100).",
                        )
                        resolved_gaps.append(gid)

            # Fail-closed gate check BEFORE evaluating passage: any still-open P0/P1 (including Scout P0/P1 or cross-ticket deduped blockers!) blocks pass!
            gate = check_report(verdict.summary or final_summary, gaps_dir=self.config.gaps_dir, ticket_id=ticket.id)
            blockers_by_id: dict[str, dict[str, Any]] = {
                g["id"]: g for g in ((gate.get("gap_gate") or {}).get("blockers") or []) if g.get("id")
            }
            for gid, g in round_blocking_gaps.items():
                blockers_by_id.setdefault(gid, g)
            remaining_blockers = list(blockers_by_id.values())
            if remaining_blockers:
                for g in remaining_blockers:
                    fix_line = f"[{g['severity']} {g['id']}] {g['title']}" + (f" -> {g['fix_hint']}" if g.get("fix_hint") else "")
                    if fix_line not in verdict.must_fix:
                        verdict.must_fix.append(fix_line)
                verdict.verdict = "rework"

            decision = evaluate_stop_rules(
                verdict,
                previous_score=previous_score,
                round_num=round_num,
                pass_threshold=self.config.pass_threshold,
                p2_pass_threshold=self.config.p2_pass_threshold,
                min_critical_dim=self.config.min_critical_dim,
                max_rounds_safety_cap=max_rounds,
            )

            if decision.passed and (not gate["ok"] or remaining_blockers):
                final_status = "needs_human"
                if not gate["ok"]:
                    final_reason = f"Blocked by pre-delivery redline gate: {gate['violations']}"
                else:
                    ids_str = ", ".join(g["id"] for g in remaining_blockers)
                    final_reason = f"Blocked by open P0/P1 gap(s) ({ids_str})."
            else:
                final_status = decision.outcome
                final_reason = decision.reason
                if remaining_blockers and final_status == "reworking":
                    ids_str = ", ".join(g["id"] for g in remaining_blockers)
                    final_reason = f"Blocked by open P0/P1 gap(s) ({ids_str}); triggering rework."

            self.scores.append(ticket_id=ticket.id, round_num=round_num, outcome=final_status, verdict=verdict)
            self.store.update_ticket(
                ticket.id,
                status=final_status,
                current_round=round_num,
                latest_score=verdict.total,
                latest_summary=verdict.summary or final_summary,
            )
            self.store.record_event(
                "review_completed",
                judge_role.name,
                {
                    "round": round_num,
                    "score": verdict.total,
                    "outcome": final_status,
                    "cross_vendor": cross_vendor,
                    "open_blockers": [g["id"] for g in remaining_blockers],
                    "reason": final_reason,
                },
                ticket.id,
            )
            round_history.append(
                {
                    "round": round_num,
                    "score": verdict.total,
                    "verdict": verdict.verdict,
                    "outcome": final_status,
                    "reason": final_reason,
                    "cross_vendor": cross_vendor,
                    "scout_gaps": scout_gaps_created,
                    "judge_gaps": judge_gaps,
                    "resolved_gaps": resolved_gaps,
                    "remaining_blockers": [g["id"] for g in remaining_blockers],
                    "must_fix": verdict.must_fix,
                }
            )

            if not decision.should_rework or final_status != "reworking":
                break
            previous_score = verdict.total
            feedback_items = list(verdict.must_fix)

        updated = self.store.get_ticket(ticket.id)
        return {
            "ok": final_status == "passed",
            "ticket": updated.to_dict() if updated else ticket.to_dict(),
            "status": final_status,
            "reason": final_reason,
            "rounds": round_history,
        }

    def _fail_role(
        self,
        ticket: Ticket,
        role: RoleConfig,
        *,
        round_num: int,
        error: str,
        rounds: list[dict[str, Any]],
    ) -> dict[str, Any]:
        reason = f"Role `{role.name}` ({role.capability}) failed in round {round_num}: {error}"
        self.store.update_ticket(ticket.id, status="failed", current_round=round_num, latest_summary=reason)
        self.store.record_event(
            "role_failed",
            role.name,
            {"round": round_num, "capability": role.capability, "error": error},
            ticket.id,
        )
        updated = self.store.get_ticket(ticket.id)
        return {
            "ok": False,
            "ticket": updated.to_dict() if updated else ticket.to_dict(),
            "status": "failed",
            "reason": reason,
            "rounds": rounds,
        }

    def _exec_single(
        self,
        ticket: Ticket,
        role: RoleConfig,
        *,
        round_num: int,
        mem_ctx: str,
        user_prompt: str,
        work_dir: Path,
        context: dict[str, Any],
    ):
        started = utc_now_iso()
        sys_prompt = role.render_system_prompt(mem_ctx)
        res = invoke_role(
            role,
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            work_dir=work_dir,
            sandbox_root=self.sandbox_root,
            context=context,
        )
        ended = utc_now_iso()
        self.store.record_run(
            ticket_id=ticket.id,
            round_num=round_num,
            role=role.name,
            backend_kind=role.backend.kind,
            model=role.backend.model,
            status="ok" if res.ok else "error",
            summary=(res.text or res.error)[:600],
            output=res.parsed_json or {"text": res.text, "error": res.error},
            started_at=started,
            ended_at=ended,
        )
        return res
