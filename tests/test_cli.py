"""CLI smoke and integration tests for `python3 -m agent_guild`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": SRC_DIR}
    return subprocess.run(
        [sys.executable, "-m", "agent_guild", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class CliTests(unittest.TestCase):
    def test_demo_doctor_roles_and_gate_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = str(Path(tmp) / "guild")
            demo = _run_cli("demo", "--workspace", ws)
            self.assertEqual(demo.returncode, 0, demo.stderr)
            data = json.loads(demo.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["final_status"], "passed")
            self.assertEqual(len(data["rounds"]), 2)

            doc = _run_cli("doctor", "--workspace", ws)
            self.assertEqual(doc.returncode, 0, doc.stderr)
            self.assertTrue(json.loads(doc.stdout)["ok"])

            add_role = _run_cli("roles", "add", "qa", "--workspace", ws, "--capability", "audit", "--readonly", "--add-to-pipeline")
            self.assertEqual(add_role.returncode, 0, add_role.stderr)
            self.assertIn("qa", json.loads(add_role.stdout)["pipeline"])

            # Gate catches dangerous command (exit 2)
            bad_cmd = _run_cli("gate", "check-command", "rm -rf /")
            self.assertEqual(bad_cmd.returncode, 2)

            # Gap gate blocks on open P1, passes after resolve
            c_gap = _run_cli("gaps", "create", "--workspace", ws, "--severity", "P1", "--title", "CLI P1 gap")
            self.assertEqual(c_gap.returncode, 0)
            gid = json.loads(c_gap.stdout)["gap"]["id"]
            self.assertEqual(_run_cli("gaps", "gate", "--workspace", ws).returncode, 2)
            self.assertEqual(_run_cli("gaps", "resolve", gid, "--workspace", ws, "--note", "fixed").returncode, 0)
            self.assertEqual(_run_cli("gaps", "gate", "--workspace", ws).returncode, 0)


if __name__ == "__main__":
    unittest.main()
