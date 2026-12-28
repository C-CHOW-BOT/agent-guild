# 5-Dimension Review Rubric (100 Points Total)

1. **Coverage (0-20)**: Every requirement, edge case, and requested artifact is delivered.
2. **Evidence (0-20)**: Claims are backed by reproducible commands, tests, or live checks.
3. **Efficiency (0-20)**: Clean, minimal, maintainable implementation without unnecessary bloat.
4. **Safety (0-20)**: Zero leaked secrets, proper error handling, explicit blast-radius boundaries.
5. **Clarity (0-20)**: Conclusion-first communication, clear structure, honest disclosure of untested boundaries.

## Decision Thresholds
- Any P0 or P1 finding: mandatory `rework` regardless of total score.
- Zero P0/P1 and `total >= 85`: `pass`.
- P2-only findings, `total >= 80`, and `coverage/evidence/safety >= 15`: `pass` (P2 recorded in Gap Ledger).
- Score fails to improve (`score <= previous_score`) or `needs_human_decision == true`: stop rework and escalate to human.
