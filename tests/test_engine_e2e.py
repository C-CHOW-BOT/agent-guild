"""End-to-end multi-agent pipeline tests (3-agent, 4-agent, custom 5th role, rework & stop loops)."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_guild.config import BackendConfig, GuildConfig, init_workspace, scaffold_custom_role
from agent_guild.engine import GuildEngine


class EngineE2ETests(unittest.TestCase):
    def test_four_agent_sabotage_rework_and_pass_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = init_workspace(Path(tmp) / "ws", include_planner=True)
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(
                title="Release checklist verification",
                request="Produce verified release checklist.",
                actor="owner",
            )
            res = engine.run_ticket(t.id, runtime_context={"simulate_defect_round1": True})

            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "passed")
            self.assertEqual(len(res["rounds"]), 2)
            # Round 1: 64 -> rework, Scout + Judge record P1 gap
            self.assertEqual(res["rounds"][0]["score"], 64)
            self.assertEqual(res["rounds"][0]["outcome"], "reworking")
            self.assertTrue(res["rounds"][0]["cross_vendor"])
            self.assertTrue(res["rounds"][0]["scout_gaps"])
            # Round 2: 96 -> pass, prior P1 gap automatically verified resolved
            self.assertEqual(res["rounds"][1]["score"], 96)
            self.assertEqual(res["rounds"][1]["outcome"], "passed")
            self.assertTrue(res["rounds"][1]["resolved_gaps"])

            # Release gate passes with zero open P0/P1
            code, gate = engine.gaps.gate(ticket_id=t.id)
            self.assertEqual(code, 0)
            self.assertTrue(gate["pass"])

            # Verify all 4 roles actually ran
            runs = engine.store.get_runs(t.id)
            seen_roles = {r["role"] for r in runs}
            self.assertEqual(seen_roles, {"planner", "builder", "scout", "judge"})

    def test_stall_stops_without_infinite_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = init_workspace(Path(tmp) / "ws")
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(title="Stalling task", request="Try fixing.", actor="owner")
            res = engine.run_ticket(t.id, runtime_context={"simulate_stall": True})
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "stopped_no_improvement")
            self.assertEqual(len(res["rounds"]), 2)

    def test_human_decision_escalates_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = init_workspace(Path(tmp) / "ws")
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(title="Ambiguous task", request="Pick public scope.", actor="owner")
            res = engine.run_ticket(t.id, runtime_context={"simulate_human_gate": True})
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "needs_human")
            self.assertEqual(len(res["rounds"]), 1)

    def test_custom_fifth_role_extensibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            cfg = init_workspace(ws, include_planner=True)
            scaffold_custom_role(ws, "security", capability="audit", readonly=True, backend_kind="mock")
            cfg = GuildConfig.load(ws)
            cfg.pipeline = ["planner", "builder", "scout", "security", "judge"]
            cfg.save()
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(title="5-agent run", request="Ship verified feature.")
            res = engine.run_ticket(t.id)
            self.assertTrue(res["ok"])
            seen_roles = {r["role"] for r in engine.store.get_runs(t.id)}
            self.assertEqual(seen_roles, {"planner", "builder", "scout", "security", "judge"})

    def test_scout_p0_blocks_pass_even_when_judge_scores_96(self) -> None:
        """Regression test: Scout emitting a P0 gap must block pass even if Judge ignores it and gives 96/100."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            cfg = init_workspace(ws)
            cfg.roles["scout"].backend = BackendConfig(
                kind="shell",
                model="local-sh",
                command=[
                    "python3",
                    "-c",
                    'print(\'<!-- guild-gap: {"severity":"P0","title":"Critical auth bypass","evidence":"missing check","fix_hint":"add auth","target":"auth.py"} -->\')',
                ],
            )
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(title="Scout P0 gate test", request="Ship verified feature.")
            res = engine.run_ticket(t.id)
            self.assertFalse(res["ok"])
            self.assertNotEqual(res["status"], "passed")
            # P0 gap must stay open and block the release gate
            code, gate = engine.gaps.gate(ticket_id=t.id)
            self.assertEqual(code, 2)
            self.assertEqual(gate["open_p0"], 1)

            # Re-dispatching a second ticket B that hits the SAME deduped P0 must STILL be blocked (never pass!)
            t_b = engine.dispatch_ticket(title="Scout P0 repeat ticket B", request="Ship verified feature again.")
            res_b = engine.run_ticket(t_b.id)
            self.assertFalse(res_b["ok"])
            self.assertNotEqual(res_b["status"], "passed")
            code_b, gate_b = engine.gaps.gate(ticket_id=t_b.id)
            self.assertEqual(code_b, 2)
            self.assertEqual(gate_b["open_p0"], 1)
            self.assertIn(t.id, gate_b["blockers"][0]["ticket_ids"])
            self.assertIn(t_b.id, gate_b["blockers"][0]["ticket_ids"])

    def test_prior_p1_remains_open_if_judge_omits_resolved_gaps(self) -> None:
        """Prior-round P1 gap must NOT be auto-closed unless Judge explicitly lists its ID in resolved_gaps."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = init_workspace(Path(tmp) / "ws")
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(title="Explicit resolution test", request="Fix deliverable.")
            res = engine.run_ticket(
                t.id,
                runtime_context={"simulate_defect_round1": True, "simulate_judge_omit_resolved_gaps": True},
            )
            self.assertFalse(res["ok"])
            self.assertNotEqual(res["status"], "passed")
            code, gate = engine.gaps.gate(ticket_id=t.id)
            self.assertEqual(code, 2)
            self.assertGreaterEqual(gate["open_p1"], 1)

    def test_scout_and_planner_failures_fail_ticket_immediately(self) -> None:
        """Regression test: audit (Scout) or plan (Planner) errors must never be treated as clean passes."""
        with tempfile.TemporaryDirectory() as tmp:
            ws1 = Path(tmp) / "ws1"
            cfg1 = init_workspace(ws1)
            cfg1.roles["scout"].backend = BackendConfig(
                kind="shell",
                model="local-sh",
                command=["python3", "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"],
            )
            e1 = GuildEngine(cfg1)
            t1 = e1.dispatch_ticket(title="Scout crash test", request="Run pipeline.")
            r1 = e1.run_ticket(t1.id)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["status"], "failed")
            self.assertIn("scout", r1["reason"])

            ws2 = Path(tmp) / "ws2"
            cfg2 = init_workspace(ws2, include_planner=True)
            cfg2.roles["planner"].backend = BackendConfig(
                kind="shell",
                model="local-sh",
                command=["python3", "-c", "import sys; sys.exit(2)"],
            )
            e2 = GuildEngine(cfg2)
            t2 = e2.dispatch_ticket(title="Planner crash test", request="Run pipeline.")
            r2 = e2.run_ticket(t2.id)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["status"], "failed")
            self.assertIn("planner", r2["reason"])

    def test_dispatch_with_repo_creates_isolated_git_worktree(self) -> None:
        """Dispatching with `repo_dir` wires `create_isolated_worktree` into the ticket lifecycle."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e.com", "commit", "-qm", "init"],
                check=True,
            )
            cfg = init_workspace(root / "ws")
            engine = GuildEngine(cfg)
            t = engine.dispatch_ticket(title="Repo ticket", request="Ship change.", repo_dir=repo)
            wt = Path(t.work_dir)
            self.assertTrue((wt / ".git").exists())
            branch = subprocess.check_output(["git", "-C", str(wt), "branch", "--show-current"], text=True).strip()
            self.assertTrue(branch.startswith("agent-builder/tkt-"))
            res = engine.run_ticket(t.id)
            self.assertTrue(res["ok"])
            self.assertTrue((wt / "deliverable.md").is_file())


if __name__ == "__main__":
    unittest.main()
