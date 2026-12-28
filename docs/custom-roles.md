# Adding Custom Roles (Scaling Beyond 2 or 3 Agents)

Every role lives in `<workspace>/roles/<role_name>/`:

```text
roles/<role_name>/
├── role.json          # capability, permissions, backend/model, concurrency
├── scope.md           # what the role owns and must not do
├── communication.md   # how it writes updates and prevents ping-pong loops
├── delivery.md        # pre-delivery verification checklist
└── rubric.md          # optional (used by review roles)
```

## Quick Scaffold

```bash
# Example: add a read-only security auditor role
agent-guild roles add security \
  --workspace .guild \
  --capability audit \
  --readonly \
  --backend claude \
  --model claude-sonnet-4 \
  --add-to-pipeline
```

## Supported Capabilities

- `plan`: runs once before Round 1 to generate a plan and acceptance criteria.
- `build`: executes work in the ticket's isolated workspace (re-runs on rework rounds).
- `audit`: runs after Build in read-only mode; any `<!-- guild-gap: {...} -->` markers in its output are automatically ingested into the Gap Ledger.
- `review`: produces a structured 5-dimension JSON verdict driving pass / rework / escalation.
- `custom`: executes alongside Build stages with your custom prompts and backend.

## Per-Ticket Pipeline Override

You can override the default `guild.json` pipeline for any ticket:

```bash
agent-guild dispatch \
  --workspace .guild \
  --title "Audit auth middleware" \
  --request "Inspect token verification and list any P0/P1 risks." \
  --pipeline "scout,security,judge" \
  --run
```
