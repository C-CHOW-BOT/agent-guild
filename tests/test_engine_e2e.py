"""End-to-end multi-agent pipeline tests (3-agent, 4-agent, custom 5th role, rework & stop loops)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_guild.config import GuildConfig, init_workspace, scaffold_custom_role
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


if __name__ == "__main__":
    unittest.main()
