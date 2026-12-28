"""GitHub Issue/PR poller with allowlist and anti-ping-pong protection."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .engine import GuildEngine

NOISE_ONLY_RE = re.compile(
    r"^\s*(?:thanks?|thx|lgtm|ok|okay|ack|received|got it|收到|谢谢|好的)[!！.。]*\s*$",
    re.IGNORECASE,
)


def is_actionable_comment(body: str, *, bot_login: str) -> bool:
    """Filter out empty acknowledgements or unaddressed chatter to prevent agent ping-pong."""
    text = (body or "").strip()
    if not text:
        return False
    mention = f"@{bot_login}"
    if mention.lower() not in text.lower():
        return False
    without_mention = re.sub(re.escape(mention), "", text, flags=re.IGNORECASE).strip()
    if not without_mention or NOISE_ONLY_RE.match(without_mention):
        return False
    return True


def poll_github_comments(
    engine: GuildEngine,
    *,
    repo: str,
    bot_login: str,
    gh_bin: str = "gh",
    state_file: Path | None = None,
    run_now: bool = False,
) -> dict[str, Any]:
    """Poll recent issue/PR comments via `gh api` and dispatch new actionable tickets."""
    st_path = state_file or (engine.config.state_dir / "github-poller.json")
    seen_ids: set[int] = set()
    if st_path.is_file():
        try:
            seen_ids = set(int(x) for x in json.loads(st_path.read_text(encoding="utf-8")).get("seen_ids", []))
        except (OSError, ValueError, json.JSONDecodeError):
            seen_ids = set()

    cmd = [gh_bin, "api", f"repos/{repo}/issues/comments?sort=updated&direction=desc&per_page=30"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0:
        return {"ok": False, "error": proc.stderr.strip() or f"gh api exited {proc.returncode}", "dispatched": []}

    comments = json.loads(proc.stdout or "[]")
    dispatched: list[dict[str, Any]] = []
    allow = set(engine.config.allowed_actors)

    for item in reversed(comments):
        cid = int(item.get("id", 0))
        if not cid or cid in seen_ids:
            continue
        author = str((item.get("user") or {}).get("login") or "")
        body = str(item.get("body") or "")
        seen_ids.add(cid)
        if author.lower() == bot_login.lower():
            continue
        if allow and author not in allow:
            continue
        if not is_actionable_comment(body, bot_login=bot_login):
            continue
        issue_url = str(item.get("html_url") or item.get("issue_url") or repo)
        ticket = engine.dispatch_ticket(
            title=f"GitHub {repo} comment #{cid}",
            request=f"Source: {issue_url}\nAuthor: @{author}\n\n{body}",
            source="github",
            actor=author,
            metadata={"github_repo": repo, "comment_id": cid, "url": issue_url},
        )
        entry: dict[str, Any] = {"ticket_id": ticket.id, "comment_id": cid, "author": author}
        if run_now:
            res = engine.run_ticket(ticket.id)
            entry["status"] = res["status"]
        dispatched.append(entry)

    st_path.parent.mkdir(parents=True, exist_ok=True)
    st_path.write_text(json.dumps({"seen_ids": sorted(seen_ids)[-500:]}, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "checked": len(comments), "dispatched": dispatched}
