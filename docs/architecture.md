# Architecture Deep Dive

## 1. Why N Specialized Agents Instead of One (or Just Two)

A single coding agent both writing and grading its own work suffers from confirmation bias. Splitting into two agents (**Builder** + **Judge**) eliminates self-grading, but real engineering teams quickly need more than two roles:

- **Planner (`plan`)**: converts vague requests into verifiable acceptance criteria before coding starts.
- **Builder (`build`)**: implements changes in isolated per-ticket workspaces / git worktrees; never reviews or merges its own PR.
- **Scout (`audit`, read-only)**: independently inspects deliverables, checks edge cases, and emits structured `<!-- guild-gap: {...} -->` findings without write access.
- **Judge (`review`)**: scores deliverables across 5 dimensions (20 pts each), enforces P0/P1 vetoes, verifies fixes directly, and decides when to pass, rework, or stop.
- **Custom roles**: e.g. `security`, `docs`, `qa`, `release` — declare `roles/<name>/role.json` and append to `guild.json`'s `pipeline`.

## 2. Rework State Machine & Anti-Loop Convergence

Fixed retry limits (e.g. "always stop after 2 retries") abandon tasks that are 1 fix away from passing; unlimited retries burn tokens forever. Agent Guild uses **monotonic-progress convergence**:

| Condition | Outcome |
|---|---|
| Zero P0/P1 findings, empty `must_fix`, `verdict == "pass"`, `total >= 85` | `passed` |
| Zero P0/P1 findings, empty `must_fix`, `verdict == "pass"`, `total >= 80`, and `coverage/evidence/safety >= 15` | `passed` (P2 logged in Gap Ledger) |
| `needs_human_decision == true` | `needs_human` (stop loop) |
| Failed review with empty `must_fix` | `needs_human` (never dispatch empty rework!) |
| `score <= previous_score` | `stopped_no_improvement` (stop loop) |
| Reached `max_rounds_safety_cap` | `needs_human` |
| Otherwise | `reworking` (feed `must_fix` back to Builder) |

## 3. Permanent-ID Gap Ledger (`state/gaps/GAP-XXXX.json`)

- **One file per gap**: eliminates monolithic JSON write contention across concurrent roles.
- **Permanent monotonic IDs**: IDs are allocated under an exclusive `fcntl.flock` and never reused.
- **Fail-closed gate**: `agent-guild gaps gate` exits `0` (zero open P0/P1), `2` (open P0/P1 blockers), or `3` (symlink hazard or corrupt JSON).

## 4. Bounded Memory & Nightly Dreaming

Unbounded memory files grow into noisy logs that degrade agent prompts. Agent Guild enforces strict caps:
- `memory/MEMORY.md`: max **250 lines** (trims oldest entries automatically when exceeded).
- `memory/playbook.md`: max **40 numbered rules**.
- `memory/CHANGELOG.md`: append-only audit trail of nightly dream updates.
