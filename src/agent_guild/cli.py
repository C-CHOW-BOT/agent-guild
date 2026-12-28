"""Command-line interface for Agent Guild (`agent-guild` / `python3 -m agent_guild`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import GuildConfig, init_workspace, scaffold_custom_role
from .engine import GuildEngine
from .gaps import GapLedger, GapLedgerError
from .github_poller import poll_github_comments
from .guard import check_command, check_report
from .memory import MemoryManager, run_dream_cycle
from .rubric import ScoreLedger
from .server import create_server, load_or_create_token


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _load_engine(workspace: str) -> GuildEngine:
    ws = Path(workspace).expanduser().resolve()
    if not (ws / "guild.json").is_file():
        raise SystemExit(f"Workspace not initialized at {ws}. Run `agent-guild init --workspace {ws}` first.")
    return GuildEngine(GuildConfig.load(ws))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent-guild",
        description="Standalone multi-agent co-evolution harness (Builder, Judge, Scout, and extensible custom roles).",
    )
    parser.add_argument("--version", action="version", version=f"agent-guild {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a new Agent Guild workspace with built-in roles and memory.")
    p_init.add_argument("--workspace", default=".guild", help="Workspace directory (default: .guild)")
    p_init.add_argument("--name", default="my-guild", help="Guild name")
    p_init.add_argument("--with-planner", action="store_true", help="Include the 4th built-in role (planner) in default pipeline")
    p_init.add_argument("--overwrite-roles", action="store_true", help="Overwrite existing role directories")

    # roles
    p_roles = sub.add_parser("roles", help="List or scaffold agent roles (extensible to N roles).")
    roles_sub = p_roles.add_subparsers(dest="roles_cmd", required=True)
    p_rlist = roles_sub.add_parser("list", help="List configured roles.")
    p_rlist.add_argument("--workspace", default=".guild")
    p_radd = roles_sub.add_parser("add", help="Add a custom agent role.")
    p_radd.add_argument("role_name", help="New role slug (e.g. security, docs, qa)")
    p_radd.add_argument("--workspace", default=".guild")
    p_radd.add_argument("--capability", default="custom", help="plan|build|review|audit|merge|dispatch|custom")
    p_radd.add_argument("--title", default=None)
    p_radd.add_argument("--readonly", action="store_true")
    p_radd.add_argument("--backend", default="mock")
    p_radd.add_argument("--model", default="mock-model")
    p_radd.add_argument("--add-to-pipeline", action="store_true", help="Append the new role to guild.json pipeline")

    # dispatch
    p_disp = sub.add_parser("dispatch", help="Create a ticket and optionally run it immediately.")
    p_disp.add_argument("--workspace", default=".guild")
    p_disp.add_argument("--title", required=True)
    p_disp.add_argument("--request", required=True)
    p_disp.add_argument("--actor", default="owner")
    p_disp.add_argument("--pipeline", default=None, help="Comma-separated role names overriding default pipeline")
    p_disp.add_argument("--repo", default=None, help="Local git repository path; creates an isolated git worktree per ticket")
    p_disp.add_argument("--base-ref", default="HEAD", help="Base git ref for --repo worktree (default: HEAD)")
    p_disp.add_argument("--run", action="store_true", help="Execute the ticket immediately")
    p_disp.add_argument("--simulate-defect-round1", action="store_true", help="Mock backend: inject round-1 defect to test rework")

    # run
    p_run = sub.add_parser("run", help="Execute an existing ticket through the multi-agent pipeline.")
    p_run.add_argument("ticket_id")
    p_run.add_argument("--workspace", default=".guild")

    # tickets
    p_tkt = sub.add_parser("tickets", help="List tickets.")
    p_tkt.add_argument("--workspace", default=".guild")
    p_tkt.add_argument("--status", default="all")
    p_tkt.add_argument("--limit", type=int, default=30)

    # gaps
    p_gaps = sub.add_parser("gaps", help="Manage the permanent-ID gap ledger and release gate.")
    gaps_sub = p_gaps.add_subparsers(dest="gaps_cmd", required=True)
    p_gl = gaps_sub.add_parser("list", help="List gaps.")
    p_gl.add_argument("--workspace", default=".guild")
    p_gl.add_argument("--status", default="open")
    p_gl.add_argument("--severity", default=None)
    p_gl.add_argument("--ticket-id", default=None)

    p_gc = gaps_sub.add_parser("create", help="Create a new gap.")
    p_gc.add_argument("--workspace", default=".guild")
    p_gc.add_argument("--severity", required=True, choices=["P0", "P1", "P2"])
    p_gc.add_argument("--title", required=True)
    p_gc.add_argument("--source", default="human")
    p_gc.add_argument("--ticket-id", default="")
    p_gc.add_argument("--evidence", default="")
    p_gc.add_argument("--fix-hint", default="")
    p_gc.add_argument("--target", default="")

    p_gr = gaps_sub.add_parser("resolve", help="Resolve a gap.")
    p_gr.add_argument("gap_id")
    p_gr.add_argument("--workspace", default=".guild")
    p_gr.add_argument("--actor", default="human")
    p_gr.add_argument("--note", required=True)

    p_gw = gaps_sub.add_parser("wontfix", help="Mark a gap as wontfix.")
    p_gw.add_argument("gap_id")
    p_gw.add_argument("--workspace", default=".guild")
    p_gw.add_argument("--actor", default="human")
    p_gw.add_argument("--note", required=True)

    p_gg = gaps_sub.add_parser("gate", help="Run fail-closed zero-P0/P1 release gate (exit 0/2/3).")
    p_gg.add_argument("--workspace", default=".guild")
    p_gg.add_argument("--ticket-id", default=None)

    # gate
    p_gate = sub.add_parser("gate", help="Run pre-flight Redline Gate checks.")
    gate_sub = p_gate.add_subparsers(dest="gate_cmd", required=True)
    p_gcmd = gate_sub.add_parser("check-command", help="Check a shell command against redlines.")
    p_gcmd.add_argument("command")
    p_gcmd.add_argument("--readonly", action="store_true")
    p_grep = gate_sub.add_parser("check-report", help="Check a report file for secrets and open P0/P1 gaps.")
    p_grep.add_argument("--file", required=True)
    p_grep.add_argument("--workspace", default=".guild")
    p_grep.add_argument("--ticket-id", default=None)
    p_grep.add_argument("--no-gap-check", action="store_true")

    # dream
    p_dream = sub.add_parser("dream", help="Run nightly reflection and memory calibration cycle.")
    p_dream.add_argument("--workspace", default=".guild")
    p_dream.add_argument("--hours", type=int, default=24)

    # serve
    p_srv = sub.add_parser("serve", help="Start loopback HTTP API server and live Web Dashboard.")
    p_srv.add_argument("--workspace", default=".guild")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8780)
    p_srv.add_argument("--require-token", action="store_true", help="Protect API with a 0600 local Bearer token")
    p_srv.add_argument("--webhook-secret-env", default="GUILD_GITHUB_WEBHOOK_SECRET")

    # github-poll
    p_gh = sub.add_parser("github-poll", help="Poll a GitHub repository for actionable @mentions via `gh`.")
    p_gh.add_argument("--workspace", default=".guild")
    p_gh.add_argument("--repo", required=True, help="owner/repo")
    p_gh.add_argument("--bot-login", required=True)
    p_gh.add_argument("--gh-bin", default="gh")
    p_gh.add_argument("--run", action="store_true")

    # doctor
    p_doc = sub.add_parser("doctor", help="Inspect workspace health, cross-vendor setup, memory bounds, and gap gate.")
    p_doc.add_argument("--workspace", default=".guild")

    # demo
    p_demo = sub.add_parser("demo", help="Run an instant offline 4-agent E2E demo (Planner -> Builder -> Scout -> Judge -> Rework -> Pass -> Dream).")
    p_demo.add_argument("--workspace", default=".guild-demo")

    args = parser.parse_args(argv)

    if args.cmd == "init":
        cfg = init_workspace(
            Path(args.workspace),
            name=args.name,
            include_planner=args.with_planner,
            overwrite_roles=args.overwrite_roles,
        )
        MemoryManager(cfg.memory_dir, max_memory_lines=cfg.memory_max_lines, max_playbook_rules=cfg.playbook_max_rules)
        _print_json(
            {
                "ok": True,
                "workspace": str(cfg.workspace),
                "name": cfg.name,
                "pipeline": cfg.pipeline,
                "roles": sorted(cfg.roles.keys()),
            }
        )
        return 0

    if args.cmd == "roles":
        ws = Path(args.workspace).expanduser().resolve()
        cfg = GuildConfig.load(ws)
        if args.roles_cmd == "list":
            _print_json({"pipeline": cfg.pipeline, "roles": [r.to_dict() for r in cfg.roles.values()]})
            return 0
        if args.roles_cmd == "add":
            role = scaffold_custom_role(
                ws,
                args.role_name,
                capability=args.capability,
                title=args.title,
                readonly=args.readonly,
                backend_kind=args.backend,
                model=args.model,
            )
            if args.add_to_pipeline and role.name not in cfg.pipeline:
                cfg.pipeline.append(role.name)
                cfg.save()
            _print_json({"ok": True, "role": role.to_dict(), "pipeline": cfg.pipeline})
            return 0

    if args.cmd == "dispatch":
        engine = _load_engine(args.workspace)
        pipeline = [x.strip() for x in args.pipeline.split(",") if x.strip()] if args.pipeline else None
        repo_path = Path(args.repo).expanduser() if args.repo else None
        t = engine.dispatch_ticket(
            title=args.title,
            request=args.request,
            actor=args.actor,
            pipeline=pipeline,
            repo_dir=repo_path,
            base_ref=args.base_ref,
        )
        if args.run:
            res = engine.run_ticket(t.id, runtime_context={"simulate_defect_round1": args.simulate_defect_round1})
            _print_json(res)
            return 0 if res["ok"] else 1
        _print_json({"ok": True, "ticket": t.to_dict()})
        return 0

    if args.cmd == "run":
        engine = _load_engine(args.workspace)
        res = engine.run_ticket(args.ticket_id)
        _print_json(res)
        return 0 if res["ok"] else 1

    if args.cmd == "tickets":
        engine = _load_engine(args.workspace)
        _print_json({"items": [t.to_dict() for t in engine.store.list_tickets(status=args.status, limit=args.limit)]})
        return 0

    if args.cmd == "gaps":
        cfg = GuildConfig.load(Path(args.workspace).expanduser().resolve())
        ledger = GapLedger(cfg.gaps_dir)
        try:
            if args.gaps_cmd == "list":
                items, corrupt = ledger.list(status=args.status, severity=args.severity, ticket_id=args.ticket_id)
                _print_json({"ok": len(corrupt) == 0, "count": len(items), "gaps": items, "corrupt_files": corrupt})
                return 0 if not corrupt else 3
            if args.gaps_cmd == "create":
                rec = ledger.create(
                    severity=args.severity,
                    title=args.title,
                    source=args.source,
                    ticket_id=args.ticket_id,
                    evidence=args.evidence,
                    fix_hint=args.fix_hint,
                    target=args.target,
                )
                _print_json({"ok": True, "gap": rec})
                return 0
            if args.gaps_cmd == "resolve":
                rec = ledger.transition(args.gap_id, new_status="resolved", actor=args.actor, note=args.note)
                _print_json({"ok": True, "gap": rec})
                return 0
            if args.gaps_cmd == "wontfix":
                rec = ledger.transition(args.gap_id, new_status="wontfix", actor=args.actor, note=args.note)
                _print_json({"ok": True, "gap": rec})
                return 0
            if args.gaps_cmd == "gate":
                code, payload = ledger.gate(ticket_id=args.ticket_id)
                _print_json(payload)
                return code
        except GapLedgerError as exc:
            _print_json({"ok": False, "error": str(exc)})
            return 3

    if args.cmd == "gate":
        if args.gate_cmd == "check-command":
            res = check_command(args.command, readonly=args.readonly)
            _print_json(res)
            return 0 if res["ok"] else 2
        if args.gate_cmd == "check-report":
            text = Path(args.file).read_text(encoding="utf-8")
            cfg = GuildConfig.load(Path(args.workspace).expanduser().resolve())
            res = check_report(
                text,
                gaps_dir=None if args.no_gap_check else cfg.gaps_dir,
                ticket_id=args.ticket_id,
                check_gaps=not args.no_gap_check,
            )
            _print_json(res)
            return 0 if res["ok"] else 2

    if args.cmd == "dream":
        engine = _load_engine(args.workspace)
        res = run_dream_cycle(
            memory=engine.memory,
            store=engine.store,
            scores=engine.scores,
            gaps=engine.gaps,
            hours=args.hours,
        )
        _print_json(res)
        return 0 if res["ok"] else 1

    if args.cmd == "serve":
        import os

        cfg = GuildConfig.load(Path(args.workspace).expanduser().resolve())
        token = load_or_create_token(cfg.state_dir / "api.token") if args.require_token else None
        webhook_secret = os.environ.get(args.webhook_secret_env, "").strip() or None
        srv = create_server(cfg, host=args.host, port=args.port, auth_token=token, webhook_secret=webhook_secret)
        print(f"Agent Guild console listening on http://{args.host}:{args.port}/ (workspace={cfg.workspace})")
        if token:
            print(f"Bearer token saved to {cfg.state_dir / 'api.token'} (0600)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            srv.shutdown()
        return 0

    if args.cmd == "github-poll":
        engine = _load_engine(args.workspace)
        res = poll_github_comments(
            engine,
            repo=args.repo,
            bot_login=args.bot_login,
            gh_bin=args.gh_bin,
            run_now=args.run,
        )
        _print_json(res)
        return 0 if res["ok"] else 1

    if args.cmd == "doctor":
        cfg = GuildConfig.load(Path(args.workspace).expanduser().resolve())
        mem = MemoryManager(cfg.memory_dir, max_memory_lines=cfg.memory_max_lines, max_playbook_rules=cfg.playbook_max_rules)
        gate_code, gate = GapLedger(cfg.gaps_dir).gate()
        scores = ScoreLedger(cfg.scores_path).stats(days=7)
        report = {
            "ok": gate_code == 0 and mem.check_bounds()["ok"] and len(cfg.roles) > 0,
            "workspace": str(cfg.workspace),
            "roles_count": len(cfg.roles),
            "pipeline": cfg.pipeline,
            "cross_vendor": cfg.cross_vendor_status(),
            "memory": mem.check_bounds(),
            "gap_gate_code": gate_code,
            "gap_gate": gate,
            "scores_7d": scores,
        }
        _print_json(report)
        return 0 if report["ok"] else 1

    if args.cmd == "demo":
        ws = Path(args.workspace).expanduser().resolve()
        cfg = init_workspace(ws, name="agent-guild-demo", include_planner=True, overwrite_roles=True)
        engine = GuildEngine(cfg)
        t = engine.dispatch_ticket(
            title="Demo: verify multi-agent review & rework loop",
            request="Generate a verified release checklist deliverable; round 1 intentionally ships a DRAFT TODO to verify Scout + Judge + Rework convergence.",
            source="demo",
            actor="demo-user",
        )
        run_res = engine.run_ticket(t.id, runtime_context={"simulate_defect_round1": True})
        dream_res = run_dream_cycle(memory=engine.memory, store=engine.store, scores=engine.scores, gaps=engine.gaps)
        gate_code, gate = engine.gaps.gate(ticket_id=t.id)
        _print_json(
            {
                "ok": run_res["ok"] and gate_code == 0,
                "workspace": str(ws),
                "pipeline": cfg.pipeline,
                "ticket_id": t.id,
                "final_status": run_res["status"],
                "rounds": run_res["rounds"],
                "gap_gate": gate,
                "dream_summary": dream_res["summary"],
            }
        )
        return 0 if (run_res["ok"] and gate_code == 0) else 1

    return 2
