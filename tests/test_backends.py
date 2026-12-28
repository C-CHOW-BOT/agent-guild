"""Tests for shell, OpenAI-compatible HTTP, Anthropic HTTP, GitHub poller, and DSH bridge."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from agent_guild.backends import build_cli_command, invoke_role
from agent_guild.config import BackendConfig, RoleConfig, init_workspace
from agent_guild.dsh_bridge import process_verdict_file
from agent_guild.engine import GuildEngine
from agent_guild.github_poller import is_actionable_comment, poll_github_comments
from agent_guild.rubric import ScoreLedger


class _StubLLMHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.loads(raw.decode("utf-8"))
        if self.path.endswith("/chat/completions"):
            reply = {"choices": [{"message": {"content": json.dumps({"echo_model": body["model"], "ok": True})}}]}
        elif self.path.endswith("/v1/messages"):
            reply = {"content": [{"type": "text", "text": json.dumps({"anthropic_model": body["model"], "ok": True})}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class BackendsAndIntegrationsTests(unittest.TestCase):
    def test_shell_backend_and_readonly_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            role = RoleConfig(
                name="scout",
                title="Scout",
                capability="audit",
                readonly=True,
                backend=BackendConfig(
                    kind="shell",
                    model="local-sh",
                    command=["python3", "-c", "import os,sys; print(os.environ.get('AGENT_GUILD_READONLY'), len(sys.stdin.read()))"],
                ),
            )
            res = invoke_role(
                role,
                system_prompt="sys",
                user_prompt="hello",
                work_dir=root / "work",
                sandbox_root=root / "sb",
            )
            self.assertTrue(res.ok)
            self.assertTrue(res.text.startswith("1 "))

    def test_cli_command_builders_and_redline_guard_in_shell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp) / "work"
            # Claude: acceptEdits for builder, plan + disallowedTools for readonly
            c_build, c_in = build_cli_command(
                RoleConfig(name="builder", title="B", capability="build", readonly=False, backend=BackendConfig(kind="claude", model="sonnet")),
                work_dir=wd,
                full_prompt="hi",
            )
            self.assertIn("acceptEdits", c_build)
            self.assertIn("--model", c_build)
            self.assertEqual(c_in, "hi")

            c_ro, _ = build_cli_command(
                RoleConfig(name="scout", title="S", capability="audit", readonly=True, backend=BackendConfig(kind="claude", model="")),
                work_dir=wd,
                full_prompt="hi",
            )
            self.assertIn("plan", c_ro)
            self.assertIn("--disallowedTools", c_ro)
            self.assertNotIn("--model", c_ro)

            # Codex: --skip-git-repo-check + sandbox by role
            x_build, _ = build_cli_command(
                RoleConfig(name="builder", title="B", capability="build", readonly=False, backend=BackendConfig(kind="codex", model="o4-mini")),
                work_dir=wd,
                full_prompt="hi",
            )
            self.assertIn("--skip-git-repo-check", x_build)
            self.assertIn("workspace-write", x_build)
            self.assertEqual(x_build[-1], "-")

            x_ro, _ = build_cli_command(
                RoleConfig(name="scout", title="S", capability="audit", readonly=True, backend=BackendConfig(kind="codex", model="")),
                work_dir=wd,
                full_prompt="hi",
            )
            self.assertIn("read-only", x_ro)

            # DSH: headless profile with permission-mode + approval-policy never
            d_build, _ = build_cli_command(
                RoleConfig(name="builder", title="B", capability="build", readonly=False, backend=BackendConfig(kind="dsh", model="")),
                work_dir=wd,
                full_prompt="hi",
            )
            self.assertEqual(d_build[:3], ["dsh", "--profile", "headless"])
            self.assertIn("workspace-write", d_build)
            self.assertIn("never", d_build)

            # Gemini: passes prompt argument after -p
            g_cmd, g_in = build_cli_command(
                RoleConfig(name="builder", title="B", capability="build", readonly=False, backend=BackendConfig(kind="gemini", model="gemini-2.5-pro")),
                work_dir=wd,
                full_prompt="hello",
            )
            self.assertEqual(g_cmd[-2:], ["-p", "hello"])
            self.assertIsNone(g_in)

            # Shell command refused by guard.check_command when readonly tries git push
            bad_scout = RoleConfig(
                name="scout",
                title="S",
                capability="audit",
                readonly=True,
                backend=BackendConfig(kind="shell", model="sh", command=["git", "push", "origin", "main"]),
            )
            res = invoke_role(bad_scout, system_prompt="s", user_prompt="u", work_dir=wd, sandbox_root=Path(tmp) / "sb")
            self.assertFalse(res.ok)
            self.assertEqual(res.exit_code, 126)
            self.assertIn("refused by redline guard", res.error)

    def test_openai_and_anthropic_http_backends(self) -> None:
        srv = HTTPServer(("127.0.0.1", 0), _StubLLMHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                oa_role = RoleConfig(
                    name="builder",
                    title="Builder",
                    capability="build",
                    backend=BackendConfig(
                        kind="openai",
                        model="deepseek-chat",
                        base_url=f"http://127.0.0.1:{port}/v1",
                    ),
                )
                oa_res = invoke_role(oa_role, system_prompt="s", user_prompt="u", work_dir=root, sandbox_root=root)
                self.assertTrue(oa_res.ok)
                self.assertEqual(oa_res.parsed_json["echo_model"], "deepseek-chat")

                an_role = RoleConfig(
                    name="judge",
                    title="Judge",
                    capability="review",
                    backend=BackendConfig(
                        kind="anthropic",
                        model="claude-sonnet-4",
                        base_url=f"http://127.0.0.1:{port}",
                    ),
                )
                an_res = invoke_role(an_role, system_prompt="s", user_prompt="u", work_dir=root, sandbox_root=root)
                self.assertTrue(an_res.ok)
                self.assertEqual(an_res.parsed_json["anthropic_model"], "claude-sonnet-4")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_github_poller_filters_noise_and_dispatches_real_mentions(self) -> None:
        self.assertFalse(is_actionable_comment("@my-bot thanks!", bot_login="my-bot"))
        self.assertFalse(is_actionable_comment("@my-bot 收到", bot_login="my-bot"))
        self.assertFalse(is_actionable_comment("unrelated chatter", bot_login="my-bot"))
        self.assertTrue(is_actionable_comment("@my-bot Please fix test_auth.py", bot_login="my-bot"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = init_workspace(root / "ws")
            cfg.allowed_actors = ["alice"]
            cfg.save()
            engine = GuildEngine(cfg)

            fake_gh = root / "gh"
            comments = [
                {"id": 101, "user": {"login": "alice"}, "body": "@guild-bot thanks!", "html_url": "https://example/101"},
                {"id": 102, "user": {"login": "stranger"}, "body": "@guild-bot do X", "html_url": "https://example/102"},
                {"id": 103, "user": {"login": "alice"}, "body": "@guild-bot add health check", "html_url": "https://example/103"},
            ]
            fake_gh.write_text(f"#!/usr/bin/env python3\nimport json; print(json.dumps({comments!r}))\n", encoding="utf-8")
            os.chmod(fake_gh, 0o755)

            res = poll_github_comments(engine, repo="owner/demo", bot_login="guild-bot", gh_bin=str(fake_gh), run_now=True)
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["dispatched"]), 1)
            self.assertEqual(res["dispatched"][0]["comment_id"], 103)
            self.assertEqual(res["dispatched"][0]["status"], "passed")

            # Second poll deduplicates seen comment ids
            res2 = poll_github_comments(engine, repo="owner/demo", bot_login="guild-bot", gh_bin=str(fake_gh))
            self.assertEqual(len(res2["dispatched"]), 0)

    def test_dsh_bridge_verdict_processor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vf = root / "t1-1.json"
            vf.write_text(json.dumps({"total": 72, "verdict": "pass", "must_fix": []}), encoding="utf-8")
            out = process_verdict_file(vf, ticket_id="t1", round_num=1, previous_score=None, scores=ScoreLedger(root / "s.jsonl"), min_age_sec=0)
            self.assertIsNotNone(out)
            self.assertEqual(out["outcome"], "needs_human")
            self.assertFalse(out["should_rework"])


if __name__ == "__main__":
    unittest.main()
