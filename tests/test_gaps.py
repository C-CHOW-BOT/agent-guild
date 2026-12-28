"""Unit tests for the permanent-ID gap ledger and fail-closed release gate."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from agent_guild.gaps import GapLedger, GapLedgerError, extract_gap_markers


class GapLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.gaps_dir = Path(self.tmp.name) / "gaps"
        self.ledger = GapLedger(self.gaps_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_create_dedupe_and_severity_escalation(self) -> None:
        g1 = self.ledger.create(severity="P2", title="Missing timeout", target="client.py", source="scout")
        self.assertEqual(g1["id"], "GAP-0001")
        self.assertEqual(g1["occurrences"], 1)

        # Same title (even with extra whitespace) + target bumps occurrences and escalates P2 -> P1
        g1_again = self.ledger.create(severity="P1", title="Missing   timeout", target="client.py", source="judge")
        self.assertEqual(g1_again["id"], "GAP-0001")
        self.assertEqual(g1_again["occurrences"], 2)
        self.assertEqual(g1_again["severity"], "P1")

        # Next distinct gap gets GAP-0002
        g2 = self.ledger.create(severity="P2", title="Typo in docs", target="README.md", source="scout")
        self.assertEqual(g2["id"], "GAP-0002")

        # File permissions are owner-only 0600
        mode = (self.gaps_dir / "GAP-0001.json").stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_gate_blocks_p0_p1_allows_p2_and_passes_after_resolve(self) -> None:
        self.ledger.create(severity="P2", title="Minor cleanup", ticket_id="t1")
        code, res = self.ledger.gate(ticket_id="t1")
        self.assertEqual(code, 0)
        self.assertTrue(res["pass"])
        self.assertEqual(res["open_p2"], 1)

        p1 = self.ledger.create(severity="P1", title="Broken auth check", ticket_id="t1")
        code, res = self.ledger.gate(ticket_id="t1")
        self.assertEqual(code, 2)
        self.assertFalse(res["pass"])
        self.assertEqual(res["open_p1"], 1)

        self.ledger.transition(p1["id"], new_status="resolved", actor="judge", note="Verified fixed")
        code, res = self.ledger.gate(ticket_id="t1")
        self.assertEqual(code, 0)
        self.assertTrue(res["pass"])

    def test_cross_ticket_dedupe_associates_and_blocks_all_affected_tickets(self) -> None:
        g_a = self.ledger.create(severity="P0", title="Auth bypass", target="auth.py", ticket_id="tkt-A", source="scout")
        self.assertEqual(g_a["ticket_ids"], ["tkt-A"])

        # Same P0 recurring on ticket B dedupes into the same GAP ID, while associating ticket B too
        g_b = self.ledger.create(severity="P0", title="Auth bypass", target="auth.py", ticket_id="tkt-B", source="scout")
        self.assertEqual(g_b["id"], g_a["id"])
        self.assertEqual(g_b["ticket_ids"], ["tkt-A", "tkt-B"])

        code_a, res_a = self.ledger.gate(ticket_id="tkt-A")
        code_b, res_b = self.ledger.gate(ticket_id="tkt-B")
        code_c, res_c = self.ledger.gate(ticket_id="tkt-C")
        self.assertEqual(code_a, 2)
        self.assertEqual(res_a["open_p0"], 1)
        self.assertEqual(code_b, 2)
        self.assertEqual(res_b["open_p0"], 1)
        self.assertEqual(code_c, 0)
        self.assertTrue(res_c["pass"])

    def test_gate_fail_closed_on_corrupt_and_symlink(self) -> None:
        self.ledger.create(severity="P2", title="Valid gap")
        (self.gaps_dir / "GAP-0099.json").write_text("{corrupt json", encoding="utf-8")
        code, res = self.ledger.gate()
        self.assertEqual(code, 3)
        self.assertFalse(res["pass"])
        self.assertTrue(res["corrupt_files"])

        (self.gaps_dir / "GAP-0099.json").unlink()
        outside = Path(self.tmp.name) / "outside.json"
        outside.write_text('{"id":"GAP-0098","severity":"P2","status":"open"}', encoding="utf-8")
        os.symlink(outside, self.gaps_dir / "GAP-0098.json")
        code, res = self.ledger.gate()
        self.assertEqual(code, 3)

        with self.assertRaises(GapLedgerError):
            self.ledger.transition("GAP-0098", new_status="resolved", actor="human", note="nope")

    def test_extract_guild_gap_markers(self) -> None:
        text = (
            "Audit done.\n"
            '<!-- guild-gap: {"severity":"P1","title":"SQL injection","evidence":"line 42","fix_hint":"parameterize","target":"db.py"} -->\n'
            "<!-- guild-gap: {invalid json} -->\n"
            '<!-- guild-gap: {"severity":"P2","title":"Unused var","target":"db.py"} -->'
        )
        items = extract_gap_markers(text)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["severity"], "P1")
        self.assertEqual(items[0]["title"], "SQL injection")
        self.assertEqual(items[1]["severity"], "P2")


if __name__ == "__main__":
    unittest.main()
