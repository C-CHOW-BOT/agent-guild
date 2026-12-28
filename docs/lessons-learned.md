# Battle-Tested Lessons Learned

These are recurring failure modes observed when running always-on multi-agent teams, and how `agent-guild` prevents each one:

| Pitfall | Root Cause | Built-in Mitigation |
|---|---|---|
| Two agents ping-pong forever | Treating "thanks" / "received" as new tasks | `is_actionable_comment()` drops empty acks; rework stops on `score <= previous_score` |
| Empty rework loop | Reviewer gives `< 85` without writing concrete `must_fix` items | `evaluate_stop_rules()` escalates to `needs_human` instead of dispatching empty rework |
| Agent kills its own service | Running `restart` inside an active ticket | `check_command()` blocks self-restart; `scripts/safe_reload.sh` waits until `running_tickets == 0` |
| Stale lock blocks crash recovery | Restarting immediately after `SIGKILL` | `scripts/keepalive.sh` waits before recovery and respects `.manual-stop` |
| "Fixed" reported when live wasn't updated | Confusing PR merge with deployment | Delivery prompt & rubric require live/post-change verification |
| Memory grows into useless noise | Append-only notes with no limit | Hard caps: `MEMORY.md <= 250` lines, `playbook.md <= 40` rules |
| P2 technical debt piles up forever | Logging P2s without tracking | Permanent-ID `GAP-XXXX.json` ledger + nightly dream surfaces recurring gaps |
| "Read-only" agent still mutates files | Relying on prompt text alone | `guard.py` combines command auditing + `PATH` shims + `git pre-push` refusal (plus OS user guidance) |
| Same-vendor blind spots | Builder and Judge share one model family | `doctor` and `scores.jsonl` explicitly track `cross_vendor` ratio |
