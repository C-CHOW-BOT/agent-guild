"""Loopback HTTP API server, local inbox, GitHub webhook receiver, and Web Dashboard."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import GuildConfig, scaffold_custom_role
from .dashboard import DASHBOARD_HTML
from .engine import GuildEngine
from .memory import run_dream_cycle


def load_or_create_token(token_file: Path) -> str:
    token_file.parent.mkdir(parents=True, exist_ok=True)
    if token_file.is_file():
        val = token_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    token = secrets.token_urlsafe(32)
    fd = os.open(str(token_file), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (token + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return token


def verify_github_signature(secret: str, body: bytes, header_sig: str) -> bool:
    if not secret or not header_sig or not header_sig.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header_sig)


def create_server(
    config: GuildConfig,
    *,
    host: str = "127.0.0.1",
    port: int = 8780,
    auth_token: str | None = None,
    webhook_secret: str | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer exposing the local control plane and dashboard."""
    engine = GuildEngine(config)

    class GuildHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover - quiet server logs
            pass

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, code: int, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not auth_token:
                return True
            hdr = self.headers.get("Authorization", "")
            if hdr == f"Bearer {auth_token}":
                return True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return False

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            if length > 2 * 1024 * 1024:
                raise ValueError("Payload too large")
            return self.rfile.read(length) if length > 0 else b""

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body()
            if not raw:
                return {}
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("JSON body must be an object")
            return obj

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)

            if path == "/":
                self._send_html(HTTPStatus.OK, DASHBOARD_HTML)
                return
            if path == "/api/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "name": engine.config.name,
                        "running_tickets": engine.store.running_count(),
                        "roles": len(engine.config.roles),
                    },
                )
                return
            if not self._check_auth():
                return

            if path == "/api/overview":
                open_gaps, _ = engine.gaps.list(status="all")
                _, gate = engine.gaps.gate()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "guild": {
                            "name": engine.config.name,
                            "pipeline": engine.config.pipeline,
                            "cross_vendor": engine.config.cross_vendor_status(),
                        },
                        "roles": [r.to_dict() for r in engine.config.roles.values()],
                        "tickets": [t.to_dict() for t in engine.store.list_tickets(limit=50)],
                        "gaps": open_gaps,
                        "gap_gate": gate,
                        "scores_7d": engine.scores.stats(days=7),
                        "memory": engine.memory.check_bounds(),
                    },
                )
                return

            if path == "/api/roles":
                self._send_json(HTTPStatus.OK, {"roles": [r.to_dict() for r in engine.config.roles.values()]})
                return

            if path == "/api/tickets":
                st = (qs.get("status") or [None])[0]
                limit = int((qs.get("limit") or ["50"])[0])
                self._send_json(
                    HTTPStatus.OK,
                    {"items": [t.to_dict() for t in engine.store.list_tickets(status=st, limit=limit)]},
                )
                return

            if path.startswith("/api/tickets/"):
                tid = path.split("/")[-1]
                t = engine.store.get_ticket(tid)
                if not t:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "ticket not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ticket": t.to_dict(), "runs": engine.store.get_runs(tid)})
                return

            if path == "/api/gaps":
                st = (qs.get("status") or ["open"])[0]
                items, corrupt = engine.gaps.list(status=st)
                code, gate = engine.gaps.gate()
                self._send_json(HTTPStatus.OK, {"items": items, "corrupt": corrupt, "gate_code": code, "gate": gate})
                return

            if path == "/api/scores":
                days = int((qs.get("days") or ["7"])[0])
                self._send_json(
                    HTTPStatus.OK,
                    {"stats": engine.scores.stats(days=days), "entries": engine.scores.read_all()[-50:]},
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/")

            # GitHub webhook fails closed unless GUILD_GITHUB_WEBHOOK_SECRET is configured and HMAC-SHA256 matches
            if path == "/api/webhook/github":
                if not webhook_secret:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"ok": False, "error": "webhook disabled: set GUILD_GITHUB_WEBHOOK_SECRET before enabling /api/webhook/github"},
                    )
                    return
                try:
                    raw = self._read_body()
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                sig = self.headers.get("X-Hub-Signature-256", "")
                if not verify_github_signature(webhook_secret, raw, sig):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "invalid signature"})
                    return
                try:
                    event = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid json"})
                    return
                comment = (event.get("comment") or {}).get("body") or (event.get("issue") or {}).get("body") or ""
                sender = ((event.get("sender") or {}).get("login")) or "github"
                if engine.config.allowed_actors and sender not in engine.config.allowed_actors:
                    self._send_json(HTTPStatus.OK, {"ok": True, "accepted": False, "reason": "sender not in allowlist"})
                    return
                issue_title = ((event.get("issue") or {}).get("title")) or "GitHub Event"
                t = engine.dispatch_ticket(title=issue_title, request=comment or issue_title, source="github", actor=sender)
                self._send_json(HTTPStatus.CREATED, {"ok": True, "accepted": True, "ticket": t.to_dict()})
                return

            if not self._check_auth():
                return

            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return

            if path == "/api/tickets":
                title = str(body.get("title", "")).strip()
                request = str(body.get("request", "")).strip()
                if not title or not request:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "title and request are required"})
                    return
                actor = str(body.get("actor", "api"))
                if engine.config.allowed_actors and actor not in engine.config.allowed_actors:
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": f"actor {actor!r} not in allowlist"})
                    return
                repo_raw = body.get("repo_dir")
                t = engine.dispatch_ticket(
                    title=title,
                    request=request,
                    source=str(body.get("source", "inbox")),
                    actor=actor,
                    pipeline=body.get("pipeline"),
                    repo_dir=Path(repo_raw).expanduser() if repo_raw else None,
                    metadata=body.get("metadata"),
                )
                if body.get("run_now"):
                    res = engine.run_ticket(t.id, runtime_context=body.get("runtime_context"))
                    self._send_json(HTTPStatus.OK, res)
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, "owned": True, "ticket": t.to_dict()})
                return

            if path.startswith("/api/tickets/") and path.endswith("/run"):
                tid = path.split("/")[-2]
                try:
                    res = engine.run_ticket(tid, runtime_context=body.get("runtime_context"))
                except KeyError:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "ticket not found"})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/roles":
                name = str(body.get("name", "")).strip()
                if not name:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "role name required"})
                    return
                try:
                    role = scaffold_custom_role(
                        engine.config.workspace,
                        name,
                        capability=str(body.get("capability", "custom")),
                        title=body.get("title"),
                        readonly=bool(body.get("readonly", False)),
                        backend_kind=str(body.get("backend_kind", "mock")),
                        model=str(body.get("model", "mock-model")),
                    )
                    engine.config.roles[role.name] = role
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, "role": role.to_dict()})
                return

            if path == "/api/gaps":
                try:
                    rec = engine.gaps.create(
                        severity=str(body.get("severity", "P2")),
                        title=str(body.get("title", "")),
                        source=str(body.get("source", "human")),
                        ticket_id=str(body.get("ticket_id", "")),
                        evidence=str(body.get("evidence", "")),
                        fix_hint=str(body.get("fix_hint", "")),
                        target=str(body.get("target", "")),
                    )
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, "gap": rec})
                return

            if path.startswith("/api/gaps/") and path.endswith("/resolve"):
                gid = path.split("/")[-2]
                try:
                    rec = engine.gaps.transition(
                        gid,
                        new_status="resolved",
                        actor=str(body.get("actor", "human")),
                        note=str(body.get("note", "resolved")),
                    )
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "gap": rec})
                return

            if path == "/api/dream":
                res = run_dream_cycle(
                    memory=engine.memory,
                    store=engine.store,
                    scores=engine.scores,
                    gaps=engine.gaps,
                    hours=int(body.get("hours", 24)),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

    return ThreadingHTTPServer((host, port), GuildHandler)
