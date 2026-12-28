"""Permanent-ID single-file-per-gap ledger (`GAP-XXXX.json`) and fail-closed release gate."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

VALID_SEVERITIES = ("P0", "P1", "P2")
BLOCKING_SEVERITIES = ("P0", "P1")
VALID_STATUSES = ("open", "resolved", "wontfix")
GAP_FILE_RE = re.compile(r"^GAP-(\d{4,})\.json$")
GAP_ID_RE = re.compile(r"^GAP-(\d{4,})$")
GUILD_GAP_COMMENT_RE = re.compile(
    r"<!--\s*guild-gap\s*:\s*(\{.*?\})\s*-->",
    re.IGNORECASE | re.DOTALL,
)


class GapLedgerError(RuntimeError):
    """Raised on symlink hazards, lock timeouts, corrupt files, or invalid inputs."""


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _dedupe_key(title: str, target: str) -> str:
    clean_title = re.sub(r"\s+", " ", title.strip().lower())
    norm = f"{target.strip().lower()}::{clean_title}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _record_ticket_ids(item: dict[str, Any]) -> list[str]:
    """Return all unique non-empty ticket IDs associated with a gap record (backward-compatible)."""
    ids: list[str] = []
    raw_list = item.get("ticket_ids")
    if isinstance(raw_list, list):
        for tid in raw_list:
            s = str(tid or "").strip()
            if s and s not in ids:
                ids.append(s)
    primary = str(item.get("ticket_id") or "").strip()
    if primary and primary not in ids:
        ids.insert(0, primary)
    return ids


def extract_gap_markers(text: str, *, max_items: int = 10) -> list[dict[str, Any]]:
    """Parse `<!-- guild-gap: {...} -->` annotations emitted by read-only Scout agents."""
    parsed: list[dict[str, Any]] = []
    for match in GUILD_GAP_COMMENT_RE.finditer(text or ""):
        if len(parsed) >= max_items:
            break
        try:
            obj = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or not str(obj.get("title", "")).strip():
            continue
        sev = str(obj.get("severity", "P2")).upper()
        if sev not in VALID_SEVERITIES:
            sev = "P2"
        parsed.append(
            {
                "severity": sev,
                "title": str(obj["title"]).strip(),
                "evidence": str(obj.get("evidence", "")).strip(),
                "fix_hint": str(obj.get("fix_hint", "")).strip(),
                "target": str(obj.get("target", "")).strip(),
            }
        )
    return parsed


class GapLedger:
    """Atomic, one-file-per-gap ledger with monotonic permanent IDs and fail-closed gating."""

    def __init__(self, gaps_dir: Path, *, lock_timeout_sec: float = 10.0) -> None:
        self.gaps_dir = gaps_dir
        self.lock_timeout_sec = lock_timeout_sec

    def _check_safe_dir(self, *, create: bool = False) -> None:
        if self.gaps_dir.parent.is_symlink():
            raise GapLedgerError(f"symlink_hazard_parent:{self.gaps_dir.parent}")
        if self.gaps_dir.is_symlink():
            raise GapLedgerError(f"symlink_hazard_dir:{self.gaps_dir}")
        if create:
            self.gaps_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.gaps_dir.is_symlink() or not self.gaps_dir.is_dir():
                raise GapLedgerError(f"unsafe_gaps_dir:{self.gaps_dir}")

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self._check_safe_dir(create=True)
        lock_path = self.gaps_dir / ".ledger.lock"
        if lock_path.is_symlink():
            raise GapLedgerError(f"symlink_hazard_lock:{lock_path}")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(lock_path), flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise GapLedgerError(f"lock_not_regular:{lock_path}")
            deadline = time.monotonic() + self.lock_timeout_sec
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise GapLedgerError(f"lock_timeout:{lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _atomic_write_json(self, target: Path, payload: dict[str, Any]) -> None:
        if target.is_symlink():
            raise GapLedgerError(f"symlink_hazard_file:{target}")
        data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(dir=str(self.gaps_dir), prefix=".tmp-gap-", suffix=".json")
        tmp_path = Path(tmp_name)
        try:
            os.chmod(tmp_path, 0o600)
            os.write(fd, data)
            os.fsync(fd)
            os.close(fd)
            fd = -1
            os.replace(tmp_path, target)
            _fsync_dir(self.gaps_dir)
        except Exception:
            if fd >= 0:
                os.close(fd)
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise

    def _scan_files(self) -> tuple[list[dict[str, Any]], list[str]]:
        self._check_safe_dir(create=False)
        if not self.gaps_dir.exists():
            return [], []
        items: list[dict[str, Any]] = []
        corrupt: list[str] = []
        for entry in sorted(self.gaps_dir.iterdir()):
            if entry.name.startswith("."):
                continue
            if not GAP_FILE_RE.match(entry.name):
                continue
            if entry.is_symlink():
                corrupt.append(f"symlink:{entry.name}")
                continue
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or "id" not in data or "severity" not in data or "status" not in data:
                    corrupt.append(f"schema:{entry.name}")
                    continue
                items.append(data)
            except (OSError, json.JSONDecodeError):
                corrupt.append(f"unreadable:{entry.name}")
        return items, corrupt

    def _next_number(self) -> int:
        seq_file = self.gaps_dir / ".sequence.json"
        seq_next = 1
        if seq_file.is_file() and not seq_file.is_symlink():
            try:
                seq_next = int(json.loads(seq_file.read_text(encoding="utf-8")).get("next_id", 1))
            except (OSError, ValueError, json.JSONDecodeError):
                seq_next = 1
        max_existing = 0
        for entry in self.gaps_dir.iterdir():
            m = GAP_FILE_RE.match(entry.name)
            if m:
                max_existing = max(max_existing, int(m.group(1)))
        num = max(seq_next, max_existing + 1)
        self._atomic_write_json(seq_file, {"next_id": num + 1, "updated_at": _utc_now()})
        return num

    def create(
        self,
        *,
        severity: str,
        title: str,
        source: str = "judge",
        ticket_id: str = "",
        evidence: str = "",
        fix_hint: str = "",
        target: str = "",
    ) -> dict[str, Any]:
        sev = severity.upper().strip()
        if sev not in VALID_SEVERITIES:
            raise GapLedgerError(f"Invalid severity: {severity!r}")
        clean_title = title.strip()
        if not clean_title:
            raise GapLedgerError("Gap title cannot be empty")
        dkey = _dedupe_key(clean_title, target)
        now = _utc_now()

        with self._locked():
            existing, corrupt = self._scan_files()
            if corrupt:
                raise GapLedgerError(f"corrupt_ledger:{','.join(corrupt)}")
            for item in existing:
                if item.get("status") == "open" and item.get("dedupe_key") == dkey:
                    item["occurrences"] = int(item.get("occurrences", 1)) + 1
                    item["updated_at"] = now
                    item["last_seen_at"] = now
                    # Preserve multi-ticket association so cross-ticket recurrences still block every affected ticket
                    tids = _record_ticket_ids(item)
                    clean_tid = ticket_id.strip()
                    if clean_tid and clean_tid not in tids:
                        tids.append(clean_tid)
                    item["ticket_ids"] = tids
                    if clean_tid and not item.get("ticket_id"):
                        item["ticket_id"] = clean_tid
                    # Escalate severity if newly reported higher severity
                    if VALID_SEVERITIES.index(sev) < VALID_SEVERITIES.index(item["severity"]):
                        item["severity"] = sev
                    if evidence and evidence not in item.get("evidence", ""):
                        item["evidence"] = (item.get("evidence", "") + "\n" + evidence).strip()
                    note = f"severity={sev}" + (f" ticket={clean_tid}" if clean_tid else "")
                    item.setdefault("history", []).append(
                        {"at": now, "action": "bumped", "actor": source, "note": note}
                    )
                    self._atomic_write_json(self.gaps_dir / f"{item['id']}.json", item)
                    return item

            num = self._next_number()
            gap_id = f"GAP-{num:04d}"
            clean_tid = ticket_id.strip()
            record = {
                "schema_version": 1,
                "id": gap_id,
                "number": num,
                "severity": sev,
                "status": "open",
                "title": clean_title,
                "evidence": evidence.strip(),
                "fix_hint": fix_hint.strip(),
                "target": target.strip(),
                "source": source,
                "ticket_id": clean_tid,
                "ticket_ids": [clean_tid] if clean_tid else [],
                "dedupe_key": dkey,
                "occurrences": 1,
                "created_at": now,
                "updated_at": now,
                "last_seen_at": now,
                "resolved_at": None,
                "resolved_by": None,
                "resolution": None,
                "history": [{"at": now, "action": "created", "actor": source, "note": f"severity={sev}"}],
            }
            path = self.gaps_dir / f"{gap_id}.json"
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(path), flags, 0o600)
            try:
                os.write(fd, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            _fsync_dir(self.gaps_dir)
            return record

    def transition(
        self,
        gap_id: str,
        *,
        new_status: str,
        actor: str,
        note: str,
    ) -> dict[str, Any]:
        if not GAP_ID_RE.match(gap_id):
            raise GapLedgerError(f"Invalid gap id: {gap_id!r}")
        if new_status not in VALID_STATUSES:
            raise GapLedgerError(f"Invalid status: {new_status!r}")
        now = _utc_now()
        with self._locked():
            path = self.gaps_dir / f"{gap_id}.json"
            if path.is_symlink():
                raise GapLedgerError(f"symlink_hazard_file:{path}")
            if not path.is_file():
                raise GapLedgerError(f"Gap not found: {gap_id}")
            record = json.loads(path.read_text(encoding="utf-8"))
            record["status"] = new_status
            record["updated_at"] = now
            if new_status in ("resolved", "wontfix"):
                record["resolved_at"] = now
                record["resolved_by"] = actor
                record["resolution"] = note.strip()
            else:
                record["resolved_at"] = None
                record["resolved_by"] = None
                record["resolution"] = None
            record.setdefault("history", []).append(
                {"at": now, "action": new_status, "actor": actor, "note": note.strip()}
            )
            self._atomic_write_json(path, record)
            return record

    def list(
        self,
        *,
        status: str = "open",
        severity: str | None = None,
        ticket_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        items, corrupt = self._scan_files()
        out: list[dict[str, Any]] = []
        for item in items:
            if status != "all" and item.get("status") != status:
                continue
            if severity and item.get("severity") != severity.upper():
                continue
            if ticket_id and ticket_id not in _record_ticket_ids(item):
                continue
            out.append(item)
        return out, corrupt

    def gate(self, *, ticket_id: str | None = None) -> tuple[int, dict[str, Any]]:
        """Fail-closed release/merge gate.

        Returns `(exit_code, payload)`:
        - 0: zero blocking P0/P1 open gaps
        - 2: one or more open P0/P1 gaps
        - 3: symlink hazard or corrupt gap files
        """
        try:
            open_gaps, corrupt = self.list(status="open", ticket_id=ticket_id)
        except GapLedgerError as exc:
            return 3, {"ok": False, "pass": False, "reason": str(exc), "corrupt_files": [str(exc)]}
        if corrupt:
            return 3, {
                "ok": False,
                "pass": False,
                "reason": "corrupt_gap_files",
                "corrupt_files": corrupt,
            }
        blockers = [g for g in open_gaps if g.get("severity") in BLOCKING_SEVERITIES]
        p2s = [g for g in open_gaps if g.get("severity") == "P2"]
        p0_count = sum(1 for g in blockers if g.get("severity") == "P0")
        p1_count = sum(1 for g in blockers if g.get("severity") == "P1")
        passed = len(blockers) == 0
        code = 0 if passed else 2
        return code, {
            "ok": passed,
            "pass": passed,
            "reason": "clean" if passed else f"open_blocking_gaps:P0={p0_count},P1={p1_count}",
            "open_p0": p0_count,
            "open_p1": p1_count,
            "open_p2": len(p2s),
            "blockers": blockers,
            "p2_warnings": p2s,
            "corrupt_files": [],
        }
