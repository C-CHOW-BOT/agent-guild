"""Unit tests for Redline Gate, secret scanner, read-only sandbox, and git worktrees."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_guild.gaps import GapLedger
from agent_guild.guard import (
    check_command,
    check_report,
    create_isolated_worktree,
    prepare_readonly_sandbox,
    scan_secrets,
)


class GuardTests(unittest.TestCase):
    def test_command_redlines_and_readonly_rules(self) -> None:
        self.assertFalse(check_command("rm -rf /")["ok"])
        self.assertFalse(check_command("git push --force origin main")["ok"])
        self.assertFalse(check_command("systemctl restart agent-guild")["ok"])
        self.assertTrue(check_command("pytest -q")["ok"])

        # Read-only role blocks writes (including quoted redirect targets) while allowing `-->` comment closings
        self.assertFalse(check_command("git commit -m test", readonly=True)["ok"])
        self.assertFalse(check_command("rm foo.txt", readonly=True)["ok"])
        self.assertFalse(check_command("echo hi > out.txt", readonly=True)["ok"])
        self.assertFalse(check_command('echo hi > "out.txt"', readonly=True)["ok"])
        self.assertFalse(check_command("echo hi > 'out.txt'", readonly=True)["ok"])
        self.assertFalse(check_command('echo hi >> "out.txt"', readonly=True)["ok"])
        self.assertFalse(check_command("cmd -- > out.txt", readonly=True)["ok"])
        self.assertTrue(check_command("git status --short", readonly=True)["ok"])
        self.assertTrue(check_command("git status 2>&1", readonly=True)["ok"])
        self.assertTrue(
            check_command(
                'python3 -c \'print("<!-- guild-gap: {\\"severity\\":\\"P0\\"} -->")\'',
                readonly=True,
            )["ok"]
        )

    def test_secret_scanner_and_report_gate(self) -> None:
        leaked = "Token: ghp_" + "A" * 30
        hits = scan_secrets(leaked)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["rule"], "github_pat")

        with tempfile.TemporaryDirectory() as tmp:
            gaps_dir = Path(tmp) / "gaps"
            GapLedger(gaps_dir).create(severity="P1", title="Unresolved bug", ticket_id="t1")
            res = check_report("All looks fine", gaps_dir=gaps_dir, ticket_id="t1")
            self.assertFalse(res["ok"])
            self.assertEqual(res["violations"][0]["rule"], "open_blocking_gaps")

            res_clean = check_report("Clean report", gaps_dir=gaps_dir, ticket_id="other-ticket")
            self.assertTrue(res_clean["ok"])

    def test_readonly_sandbox_blocks_shim_commands_and_git_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**os.environ, **prepare_readonly_sandbox(root / "sb")}

            # `rm` shim refuses execution with exit 126
            p = subprocess.run(["rm", "-f", str(root / "nope")], env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 126)
            self.assertIn("blocked in read-only role", p.stderr)

            # `git push` blocked by pre-push hook
            bare = root / "remote.git"
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            (repo / "a.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e.com", "commit", "-qm", "init"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(bare)], check=True)
            push = subprocess.run(["git", "-C", str(repo), "push", "origin", "main"], env=env, capture_output=True, text=True)
            self.assertNotEqual(push.returncode, 0)
            self.assertIn("push blocked for read-only role", push.stderr)

    def test_isolated_git_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e.com", "commit", "-qm", "init"],
                check=True,
            )
            wt = create_isolated_worktree(repo, root / "wt-1", branch_name="agent-builder/tkt-1")
            self.assertTrue((wt / ".git").exists())
            branch = subprocess.check_output(["git", "-C", str(wt), "branch", "--show-current"], text=True).strip()
            self.assertEqual(branch, "agent-builder/tkt-1")


if __name__ == "__main__":
    unittest.main()
