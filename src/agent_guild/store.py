"""SQLite ticket, round, and event persistence for Agent Guild."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Ticket:
    id: str
    title: str
    request: str
    source: str
    actor: str
    status: str  # queued | running | reviewing | reworking | passed | needs_human | stopped_no_improvement | failed
    work_dir: str
    pipeline: list[str]
    current_round: int = 0
    latest_score: int | None = None
    latest_summary: str = ""
    created_at: str = ""
    updated_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "request": self.request,
            "source": self.source,
            "actor": self.actor,
            "status": self.status,
            "work_dir": self.work_dir,
            "pipeline": self.pipeline,
            "current_round": self.current_round,
            "latest_score": self.latest_score,
            "latest_summary": self.latest_summary,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": self.metadata,
        }


class GuildStore:
    """Thread-safe SQLite store (WAL mode) for tickets, execution rounds, and audit events."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    request TEXT NOT NULL,
                    source TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    status TEXT NOT NULL,
                    work_dir TEXT NOT NULL,
                    pipeline_json TEXT NOT NULL,
                    current_round INTEGER NOT NULL DEFAULT 0,
                    latest_score INTEGER,
                    latest_summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                    round INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    backend_kind TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    output_json TEXT NOT NULL DEFAULT '{}',
                    started_at TEXT NOT NULL,
                    ended_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id TEXT,
                    kind TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_runs_ticket ON runs(ticket_id, round);
                CREATE INDEX IF NOT EXISTS idx_events_ticket ON events(ticket_id, at);
                """
            )

    def create_ticket(
        self,
        *,
        title: str,
        request: str,
        work_dir: Path,
        pipeline: list[str],
        source: str = "cli",
        actor: str = "owner",
        ticket_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Ticket:
        tid = ticket_id or f"tkt-{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        work_dir.mkdir(parents=True, exist_ok=True)
        meta = metadata or {}
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tickets (
                    id, title, request, source, actor, status, work_dir,
                    pipeline_json, current_round, latest_score, latest_summary,
                    created_at, updated_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, '', ?, ?, ?)
                """,
                (
                    tid,
                    title.strip()[:160],
                    request.strip(),
                    source,
                    actor,
                    "queued",
                    str(work_dir),
                    json.dumps(pipeline, ensure_ascii=False),
                    now,
                    now,
                    json.dumps(meta, ensure_ascii=False),
                ),
            )
            conn.execute(
                "INSERT INTO events (ticket_id, kind, actor, detail_json, at) VALUES (?, ?, ?, ?, ?)",
                (tid, "ticket_created", actor, json.dumps({"source": source, "pipeline": pipeline}), now),
            )
        return self.get_ticket(tid)  # type: ignore[return-value]

    def get_ticket(self, ticket_id: str) -> Ticket | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            return self._row_to_ticket(row) if row else None

    def list_tickets(self, *, status: str | None = None, limit: int = 50) -> list[Ticket]:
        with self._connect() as conn:
            if status and status != "all":
                rows = conn.execute(
                    "SELECT * FROM tickets WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tickets ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_ticket(r) for r in rows]

    def update_ticket(
        self,
        ticket_id: str,
        *,
        status: str | None = None,
        current_round: int | None = None,
        latest_score: int | None = None,
        latest_summary: str | None = None,
        metadata_patch: dict[str, Any] | None = None,
    ) -> Ticket:
        cur = self.get_ticket(ticket_id)
        if cur is None:
            raise KeyError(f"Ticket not found: {ticket_id}")
        now = utc_now_iso()
        new_meta = dict(cur.metadata)
        if metadata_patch:
            new_meta.update(metadata_patch)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE tickets
                SET status = ?, current_round = ?, latest_score = ?, latest_summary = ?,
                    updated_at = ?, metadata_json = ?
                WHERE id = ?
                """,
                (
                    status if status is not None else cur.status,
                    current_round if current_round is not None else cur.current_round,
                    latest_score if latest_score is not None else cur.latest_score,
                    latest_summary if latest_summary is not None else cur.latest_summary,
                    now,
                    json.dumps(new_meta, ensure_ascii=False),
                    ticket_id,
                ),
            )
        return self.get_ticket(ticket_id)  # type: ignore[return-value]

    def record_run(
        self,
        *,
        ticket_id: str,
        round_num: int,
        role: str,
        backend_kind: str,
        model: str,
        status: str,
        summary: str,
        output: dict[str, Any],
        started_at: str,
        ended_at: str,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO runs (
                    ticket_id, round, role, backend_kind, model,
                    status, summary, output_json, started_at, ended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticket_id,
                    round_num,
                    role,
                    backend_kind,
                    model,
                    status,
                    summary,
                    json.dumps(output, ensure_ascii=False),
                    started_at,
                    ended_at,
                ),
            )
            return int(cur.lastrowid)

    def get_runs(self, ticket_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE ticket_id = ? ORDER BY id ASC",
                (ticket_id,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "id": r["id"],
                        "ticket_id": r["ticket_id"],
                        "round": r["round"],
                        "role": r["role"],
                        "backend_kind": r["backend_kind"],
                        "model": r["model"],
                        "status": r["status"],
                        "summary": r["summary"],
                        "output": json.loads(r["output_json"]),
                        "started_at": r["started_at"],
                        "ended_at": r["ended_at"],
                    }
                )
            return out

    def record_event(self, kind: str, actor: str, detail: dict[str, Any], ticket_id: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO events (ticket_id, kind, actor, detail_json, at) VALUES (?, ?, ?, ?, ?)",
                (ticket_id, kind, actor, json.dumps(detail, ensure_ascii=False), utc_now_iso()),
            )

    def recent_events(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "ticket_id": r["ticket_id"],
                    "kind": r["kind"],
                    "actor": r["actor"],
                    "detail": json.loads(r["detail_json"]),
                    "at": r["at"],
                }
                for r in rows
            ]

    def running_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM tickets WHERE status IN ('running', 'reviewing', 'reworking')"
            ).fetchone()
            return int(row["c"]) if row else 0

    @staticmethod
    def _row_to_ticket(row: sqlite3.Row) -> Ticket:
        return Ticket(
            id=row["id"],
            title=row["title"],
            request=row["request"],
            source=row["source"],
            actor=row["actor"],
            status=row["status"],
            work_dir=row["work_dir"],
            pipeline=json.loads(row["pipeline_json"]),
            current_round=int(row["current_round"]),
            latest_score=int(row["latest_score"]) if row["latest_score"] is not None else None,
            latest_summary=row["latest_summary"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            metadata=json.loads(row["metadata_json"]),
        )
