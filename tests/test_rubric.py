"""Unit tests for 5-dimension rubric scoring, stop conditions, and score ledger."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_guild.rubric import ReviewVerdict, ScoreLedger, evaluate_stop_rules


class RubricTests(unittest.TestCase):
    def test_pass_above_85_no_blockers(self) -> None:
        v = ReviewVerdict.from_dict(
            {
                "dimensions": {"coverage": 18, "evidence": 18, "efficiency": 17, "safety": 19, "clarity": 17},
                "verdict": "pass",
                "findings": [],
                "must_fix": [],
            }
        )
        self.assertEqual(v.total, 89)
        dec = evaluate_stop_rules(v, previous_score=None, round_num=1)
        self.assertTrue(dec.passed)
        self.assertEqual(dec.outcome, "passed")

    def test_p1_vetoes_even_high_score(self) -> None:
        v = ReviewVerdict.from_dict(
            {
                "dimensions": {"coverage": 19, "evidence": 19, "efficiency": 19, "safety": 16, "clarity": 19},
                "verdict": "pass",
                "findings": [{"severity": "P1", "title": "Auth bypass on edge route", "fix_hint": "Enforce token check"}],
            }
        )
        self.assertEqual(v.total, 92)
        dec = evaluate_stop_rules(v, previous_score=None, round_num=1)
        self.assertFalse(dec.passed)
        self.assertEqual(dec.outcome, "reworking")
        self.assertTrue(dec.should_rework)

    def test_p2_only_pass_rule_and_critical_dim_floor(self) -> None:
        v_ok = ReviewVerdict.from_dict(
            {
                "dimensions": {"coverage": 16, "evidence": 16, "efficiency": 16, "safety": 16, "clarity": 16},
                "verdict": "pass",
                "findings": [{"severity": "P2", "title": "Add docstring"}],
                "must_fix": [],
            }
        )
        dec_ok = evaluate_stop_rules(v_ok, previous_score=None, round_num=1)
        self.assertTrue(dec_ok.passed)

        # Safety below 15 must NOT pass even at total 82
        v_low_safety = ReviewVerdict.from_dict(
            {
                "dimensions": {"coverage": 18, "evidence": 18, "efficiency": 18, "safety": 12, "clarity": 16},
                "verdict": "pass",
                "findings": [{"severity": "P2", "title": "Check safety"}],
                "must_fix": ["Fix safety check"],
            }
        )
        dec_bad = evaluate_stop_rules(v_low_safety, previous_score=None, round_num=1)
        self.assertFalse(dec_bad.passed)
        self.assertEqual(dec_bad.outcome, "reworking")

    def test_empty_must_fix_escalates_instead_of_empty_rework(self) -> None:
        # Regression check: verdict="pass" with score < 80 and empty must_fix must NOT dispatch empty rework
        v = ReviewVerdict.from_dict({"total": 75, "verdict": "pass", "must_fix": []})
        dec = evaluate_stop_rules(v, previous_score=None, round_num=1)
        self.assertEqual(dec.outcome, "needs_human")
        self.assertFalse(dec.should_rework)

    def test_stop_on_no_improvement_and_human_decision(self) -> None:
        v_stall = ReviewVerdict.from_dict(
            {"total": 64, "verdict": "rework", "must_fix": ["Fix bug A"]}
        )
        dec = evaluate_stop_rules(v_stall, previous_score=64, round_num=2)
        self.assertEqual(dec.outcome, "stopped_no_improvement")
        self.assertFalse(dec.should_rework)

        v_human = ReviewVerdict.from_dict(
            {"total": 78, "verdict": "rework", "must_fix": ["Pick pricing tier"], "needs_human_decision": True}
        )
        dec_h = evaluate_stop_rules(v_human, previous_score=64, round_num=2)
        self.assertEqual(dec_h.outcome, "needs_human")

    def test_score_ledger_rolling_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ScoreLedger(Path(tmp) / "scores.jsonl")
            v1 = ReviewVerdict.from_dict(
                {"dimensions": {"coverage": 12, "evidence": 12, "efficiency": 14, "safety": 16, "clarity": 10}, "verdict": "rework"},
                review_model="claude-opus",
                review_vendor="anthropic",
                cross_vendor=True,
            )
            v2 = ReviewVerdict.from_dict(
                {"dimensions": {"coverage": 20, "evidence": 20, "efficiency": 18, "safety": 20, "clarity": 18}, "verdict": "pass"},
                review_model="claude-opus",
                review_vendor="anthropic",
                cross_vendor=True,
            )
            ledger.append(ticket_id="t1", round_num=1, outcome="reworking", verdict=v1)
            ledger.append(ticket_id="t1", round_num=2, outcome="passed", verdict=v2)
            st = ledger.stats(days=7)
            self.assertEqual(st["count"], 2)
            self.assertEqual(st["passed"], 1)
            self.assertEqual(st["reworking"], 1)
            self.assertEqual(st["avg_score"], 80.0)
            self.assertEqual(st["cross_vendor_ratio"], 1.0)


if __name__ == "__main__":
    unittest.main()
