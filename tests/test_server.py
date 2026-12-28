"""HTTP API, Bearer auth, live dashboard, and GitHub HMAC webhook tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from agent_guild.config import init_workspace
from agent_guild.server import create_server


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = init_workspace(Path(self.tmp.name) / "ws", include_planner=True)
        self.token = "test-secret-token"
        self.webhook_secret = "wh-secret-123"
        self.srv = create_server(
            self.cfg,
            host="127.0.0.1",
            port=0,
            auth_token=self.token,
            webhook_secret=self.webhook_secret,
        )
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body=None, headers=None, auth=True):
        hdrs = dict(headers or {})
        if auth:
            hdrs["Authorization"] = f"Bearer {self.token}"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_dashboard_health_auth_and_full_api_flow(self) -> None:
        # Dashboard & health work without auth
        st, html = self._req("GET", "/", auth=False)
        self.assertEqual(st, 200)
        self.assertIn("Agent Guild", html)

        st, body = self._req("GET", "/api/health", auth=False)
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["ok"])

        # Protected API rejects missing token
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req("GET", "/api/overview", auth=False)
        self.assertEqual(ctx.exception.code, 401)

        # Add custom role via API
        st, body = self._req("POST", "/api/roles", {"name": "docs-qa", "capability": "audit", "readonly": True})
        self.assertEqual(st, 201)
        self.assertEqual(json.loads(body)["role"]["name"], "docs-qa")

        # Dispatch & run ticket via local inbox API
        st, body = self._req(
            "POST",
            "/api/tickets",
            {"title": "API ticket", "request": "Verify end to end", "run_now": True, "runtime_context": {"simulate_defect_round1": True}},
        )
        self.assertEqual(st, 200)
        res = json.loads(body)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "passed")
        self.assertEqual(len(res["rounds"]), 2)

        # Create & resolve manual gap via API
        st, body = self._req("POST", "/api/gaps", {"severity": "P1", "title": "API manual gap"})
        self.assertEqual(st, 201)
        gid = json.loads(body)["gap"]["id"]
        st, body = self._req("POST", f"/api/gaps/{gid}/resolve", {"actor": "owner", "note": "Fixed"})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["gap"]["status"], "resolved")

        # Run dream via API
        st, body = self._req("POST", "/api/dream", {})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_github_webhook_hmac_verification(self) -> None:
        payload = json.dumps({"sender": {"login": "octocat"}, "issue": {"title": "Fix bug"}, "comment": {"body": "Please fix"}}).encode("utf-8")
        # Bad signature -> 403
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req("POST", "/api/webhook/github", payload, headers={"X-Hub-Signature-256": "sha256=deadbeef"}, auth=False)
        self.assertEqual(ctx.exception.code, 403)

        # Valid signature -> 201
        sig = "sha256=" + hmac.new(self.webhook_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        st, body = self._req("POST", "/api/webhook/github", payload, headers={"X-Hub-Signature-256": sig}, auth=False)
        self.assertEqual(st, 201)
        self.assertTrue(json.loads(body)["accepted"])

    def test_github_webhook_fails_closed_when_secret_unset(self) -> None:
        srv2 = create_server(self.cfg, host="127.0.0.1", port=0, auth_token=self.token, webhook_secret=None)
        base2 = f"http://127.0.0.1:{srv2.server_address[1]}"
        t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
        t2.start()
        try:
            payload = json.dumps({"sender": {"login": "octocat"}, "issue": {"title": "Fix"}, "comment": {"body": "Do"}}).encode("utf-8")
            req = urllib.request.Request(
                base2 + "/api/webhook/github",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            srv2.shutdown()
            srv2.server_close()


if __name__ == "__main__":
    unittest.main()
