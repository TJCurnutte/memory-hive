# Memory Hive

Memory Hive is the local durable memory layer on this machine. Markdown under
`${HIVE_DIR}` is the source of truth; the CLI lives at `${INSTALL_DIR}/memory-hive`
(on PATH as `memory-hive`), and the MCP server (`${INSTALL_DIR}/memory_hive_mcp.py`)
provides resident zero-spawn tools (`ask_hive`, `hive_log`, `hive_learn`,
`hive_capture`, `hive_guide`).

## Path map

| Path | What it is | Who writes |
|---|---|---|
| `${HIVE_DIR}/index.md` | Shared hive overview & active silos | curator only |
| `${HIVE_DIR}/agents/<id>/log.md` | Rolling 60-entry activity journal (auto-rotated to `_archive/logs/`) | owning agent |
| `${HIVE_DIR}/agents/<id>/context.md` | Role + active focus | owning agent |
| `${HIVE_DIR}/agents/<id>/memory.md` | Durable harness/domain preferences & facts | owning agent |
| `${HIVE_DIR}/knowledge/` | Curated shared truth (`HUMAN_CONTEXT.md`, `SOUL.md`, `DOMAINS.md`) | curator only |
| `${HIVE_DIR}/learnings/raw/<id>/` | Lint-valid reusable engineering/ops lessons | any agent, own subdir |
| `${HIVE_DIR}/learnings/distilled/` | Promoted cross-harness patterns, mistakes, wins | curator only |
| `${HIVE_DIR}/raw/` | Ambient streams, explicit X bookmarks, and harvested references | hooks / harvester |

## Resolve your agent id

Use your harness or domain silo under `${HIVE_DIR}/agents/`. `main` is the
default and the curator; pick the silo that matches where you are running when
one exists (for example a `claude`, `cursor`, `codex`, `factory`, or project
name). Never stall a session to ask which silo to use, and do not create
ephemeral per-subtask silos during swarm/cohort runs — log under the host silo
with a `[role]` prefix instead.

## Workflow 1 — Hydrate on demand (before substantive or cross-session work)

1. **Never blindly read full `log.md` or `index.md` files on boot.** They are
   append-only journals; reading them costs more context than most tasks.
2. Prefer MCP `ask_hive` (`max_tokens: 1200`, optional `for_agent: "<id>"` which
   boosts your silo while keeping `knowledge/`, `distilled/`, and cross-harness
   learnings reachable).
3. CLI fallback: `memory-hive recall bundle "<task>" --for <id> --max-tokens 1200 --cache`.
4. Expand specific citations with `memory-hive recall expand <code>`.
5. Read `knowledge/HUMAN_CONTEXT.md` or `agents/<id>/memory.md` directly only
   when operator preferences or harness-specific durable notes apply.

## Workflow 2 — Retrieve (when the user references prior work)

| Need | Command |
|---|---|
| Simple term match | `memory-hive search "term"` |
| Filtered match (silo/kind/regex) | `memory-hive query "term" --silo <id> --kind memory` |
| Ranked, cited context | MCP `ask_hive` (plain) or `memory-hive recall "task context"` |
| Token-budgeted bundle | MCP `ask_hive` (`max_tokens: 1200`, `for_agent: "<id>"`) or `memory-hive recall bundle "task context" --for <id> --max-tokens 1200 --cache` |
| Expand a HiveCode | `memory-hive recall expand <code>` |

## Workflow 3 — Write back (substantive changes only)

```sh
memory-hive log --agent <id> "<what changed, one line>"
memory-hive learn --agent <id> "<imperative rule>" \
    --context "<one line: where it came up>" \
    --kind pattern|win|mistake|insight [--confidence low|medium|high]
```

- **Skip logging trivial Q&A, read-only audits, and quiet/no-op scheduled runs.**
  Routine quiet heartbeats (`quiet pass`, `0 findings`, `no new activity`,
  `0 replies, 0 drafts, 0 apps`) are ignored automatically unless `--force` is
  passed, because they pollute recall and invalidate the bundle cache.
- Harness-specific preferences belong in `agents/<id>/memory.md`.
- Generalizable engineering or operational lessons belong in `memory-hive learn`.

## Lane rules (hard limits)

- Write only to `${HIVE_DIR}/agents/<your-id>/` and
  `${HIVE_DIR}/learnings/raw/<your-id>/`.
- Never write to another agent's silo, and never read one unless that agent's
  operator explicitly asks.
- Never write directly to `knowledge/`, `learnings/distilled/`, `index.md`, or
  `curator/` unless acting as the curator on explicit user request.

## Workflow 4 — Curate & health

- `memory-hive status --full` — one-screen health & index receipt.
- `memory-hive doctor` — wiring, triplet, sync, and registry checks.
- `sh ${INSTALL_DIR}/check-compliance.sh --since 7d` — fast O(N) silo check.
- Curation verbs (curator only): `memory-hive curate [--apply]`,
  `promote <raw-file>`, `confidence`, `dedup`, `conflicts --write`, `stale`.
- Background git sync runs every 15 minutes via launchd/cron under a PID-checked
  lockfile. `sh ${INSTALL_DIR}/update.sh` pulls synced hive data and refreshes
  the local index; it never overwrites files you have filled in.
