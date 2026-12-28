"""Unit tests for bounded memory caps and nightly dreaming reflection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_guild.gaps import GapLedger
from agent_guild.memory import MemoryManager, run_dream_cycle
from agent_guild.rubric import ReviewVerdict, ScoreLedger
from agent_guild.store import GuildStore


class MemoryAndDreamTests(unittest.TestCase):
    def test_memory_line_cap_and_playbook_rule_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mm = MemoryManager(Path(tmp) / "memory", max_memory_lines=12, max_playbook_rules=6)
            for i in range(15):
                res = mm.append_memory_entry(f"Fact #{i}")
                self.assertLessEqual(res["memory_lines"], 12)
                self.assertTrue(res["ok"])

            # Default playbook starts with 5 rules; 6th succeeds, 7th hits cap
            r6 = mm.add_playbook_rule("Always verify git worktree isolation.")
            self.assertTrue(r6["added"])
            r7 = mm.add_playbook_rule("Seventh rule exceeds cap.")
            self.assertFalse(r7["added"])
            self.assertEqual(r7["reason"], "playbook_rule_cap_reached")

    def test_nightly_dream_surfaces_weak_dimension_and_recurring_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mm = MemoryManager(root / "memory")
            store = GuildStore(root / "guild.sqlite")
            scores = ScoreLedger(root / "scores.jsonl")
            gaps = GapLedger(root / "gaps")

            store.create_ticket(title="Demo", request="Req", work_dir=root / "w1", pipeline=["builder", "judge"])
            v = ReviewVerdict.from_dict(
                {"dimensions": {"coverage": 18, "evidence": 11, "efficiency": 18, "safety": 18, "clarity": 17}, "verdict": "rework"}
            )
            scores.append(ticket_id="t1", round_num=1, outcome="reworking", verdict=v)
            gaps.create(severity="P1", title="Missing test proof", target="app.py")
            gaps.create(severity="P1", title="Missing test proof", target="app.py")  # occurrences == 2

            res = run_dream_cycle(memory=mm, store=store, scores=scores, gaps=gaps)
            self.assertTrue(res["ok"])
            mem_text = mm.memory_file.read_text(encoding="utf-8")
            self.assertIn("evidence", mem_text)
            self.assertIn("GAP-0001", mem_text)


if __name__ == "__main__":
    unittest.main()
