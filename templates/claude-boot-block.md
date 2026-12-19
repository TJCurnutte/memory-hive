<!-- memory-hive:start -->
## Memory Hive (on demand — `${HIVE_DIR}`)

- **Agent id:** `${MEMORY_HIVE_AGENT_ID}`, or `main` when unset. Never stall a
  session to ask which silo to use.
- **No blind boot reads:** do NOT read `index.md` or whole `log.md` files on
  startup or before every turn. They are append-only journals, and reading them
  costs more context than the task itself.
- **Recall when it matters:** for cross-session work, prior bugs/decisions, or
  operator preferences, run
  `sh ${INSTALL_DIR}/memory-hive recall bundle "<task>" --for <id> --max-tokens 1200 --cache`
  (or MCP `ask_hive` when a Hive MCP server is connected). Expand a citation
  with `memory-hive recall expand <code>`.
- **Write back after substantive work:** one line with
  `memory-hive log --agent <id> "<what changed>"`, and
  `memory-hive learn --agent <id> "<imperative rule>" --context "<where it came up>"`
  for anything reusable. Skip trivial Q&A, read-only audits, and quiet/no-op
  scheduled runs; those are filtered automatically unless `--force` is passed.
- **Lane rule:** write only under `${HIVE_DIR}/agents/<id>/` and
  `${HIVE_DIR}/learnings/raw/<id>/`. Never write `knowledge/`,
  `learnings/distilled/`, `index.md`, or `curator/` — promotion is the curator's
  job.
- **Deeper contract on demand:** `memory-hive guide [paths|id|hydrate|retrieve|write|lanes|curate|health]`.
- **Updating:** the user saying "update memory hive" means run `sh ${INSTALL_DIR}/update.sh`
  (it refreshes the local index and pulls synced hive data; it never overwrites
  files you have filled in).

This block is managed by memory-hive's installer. Re-running the installer or
update.sh refreshes it; your other content is untouched.
<!-- memory-hive:end -->
