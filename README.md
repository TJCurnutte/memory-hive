<p align="center">
  <a href="https://hive.neural-forge.io">
    <img alt="Memory Hive" src="assets/hive-mark-neon.svg" width="150">
  </a>
</p>

<h1 align="center">Memory Hive</h1>

<p align="center">
  <strong>One shared local memory for every AI tool you use.</strong>
</p>

<p align="center">
  <a href="https://hive.neural-forge.io"><img alt="Website: hive.neural-forge.io" src="https://img.shields.io/badge/site-hive.neural--forge.io-8d6cff"></a>
  <img alt="Version: 4.1.0" src="https://img.shields.io/badge/version-v4.1.0-2ee6ff">
  <a href="https://github.com/TJCurnutte/memory-hive/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/TJCurnutte/memory-hive/ci.yml?branch=main&label=CI&color=39f5a8"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-ff5ca8"></a>
</p>

---

Your tools each remember their own session and forget everything the moment you
switch. Memory Hive is the shared layer underneath them: plain Markdown on your
disk, one SQLite index, and a resident MCP server that any harness can call.

- **Same context in every tool.** Start in Claude Code, continue in Codex, hand
  off to Cursor or a bot — all of them recall the same decisions, constraints,
  and hard-won fixes.
- **Scar tissue, not transcripts.** Agents write one line when something is
  learned ("OAuth refresh tokens must not be copied between machines") and
  recall only the two or three lines that match the current task.
- **Yours to read.** Memory is Markdown in Git, not opaque vectors in someone's
  database. Grep it, edit a wrong bullet, revert a bad write.

## When it earns its keep

| Situation | Verdict |
|---|---|
| One AI tool, one repo, short sessions | Skip it — `AGENTS.md` and `git log` already cover you |
| Two or more harnesses on the same projects | It pays for itself immediately |
| Long-running bots that must remember across restarts | Designed for this |
| Recurring ops/infra gotchas you keep re-explaining | The highest-value use |
| You want zero cloud accounts and no vector DB daemon | Local-first by design |

## Install

```sh
curl -fsSL https://hive.neural-forge.io/install.sh | sh
memory-hive onboard      # optional: pick silos, wire your harnesses, sync repo
```

Second computer:

```sh
curl -fsSL https://hive.neural-forge.io/install.sh | sh
memory-hive join <your-private-repo-url>
```

Wires the harnesses it detects — Claude Code, Cursor, Codex, Windsurf, OpenCode,
Gemini CLI, Hermes, and anything that speaks MCP. It never overwrites files you
have filled in: refreshed shared files land beside yours as `<file>.upstream`.

## Use it

Agents do this on their own; you can too.

```sh
memory-hive recall bundle "how do we deploy quantforge" --max-tokens 1200   # hydrate
memory-hive log --agent main "switched the indexer to set-based deletes"    # one line
memory-hive learn "verify deploys by release hash, not by assuming a push" \
  --context "stale build shipped twice" --kind mistake                     # reusable rule
memory-hive search "oauth refresh"                                          # literal search
memory-hive doctor                                                          # health
```

MCP clients get the same thing as tools: `ask_hive`, `hive_log`, `hive_learn`,
`hive_capture`, `hive_guide`. Point a client at it with `memory-hive mcp --config`.

## How it behaves at month six

The failure mode of every "memory" layer is that it fills with noise until it is
slower than thinking. These are built in, not optional:

- **Log rotation.** `log.md` rotates to 60 live entries past 120; the rest moves
  to `hive/_archive/logs/` and never touches the index again.
- **Noise suppression.** Quiet/no-op scheduled runs (`quiet pass`, `0 findings`,
  `0 replies, 0 drafts, 0 apps`) are dropped at the write gate unless `--force`.
- **Serialized sync.** One 15-minute lockfile-guarded push instead of a race per
  write, so `.git/index.lock` storms cannot happen.
- **Bounded recall.** Bundles are token-budgeted, at most two chunks per file,
  de-duplicated, and aware of shared truth (`knowledge/`, `distilled/`) even when
  you scope to one silo.

## Layout

```text
~/.memory-hive/
├── hive/
│   ├── agents/<name>/        # private silos (log, memory, context)
│   ├── learnings/raw/        # per-agent lessons, lint-validated
│   ├── learnings/distilled/  # curator-promoted cross-agent rules
│   ├── knowledge/            # shared facts (HUMAN_CONTEXT, SOUL, DOMAINS)
│   ├── raw/                  # ambient streams and explicit bookmarks
│   ├── machines/             # presence per synced computer
│   └── .hivecode/            # local SQLite FTS5 index (gitignored)
├── memory-hive               # CLI
├── memory_hive_mcp.py        # resident stdio MCP server
├── memory_hive_recall.py     # indexer + ranked recall + skill router
└── memory_hive_harvester.py  # cross-harness reference harvester
```

POSIX shell + Python 3 standard library + SQLite. No daemon, no account, no
vendor lock-in.

---

<p align="center">
  <a href="https://hive.neural-forge.io"><strong>hive.neural-forge.io</strong></a>
  &nbsp;·&nbsp;
  <a href="https://traviscurnutte.io"><strong>Travis Curnutte</strong></a>
  &nbsp;·&nbsp;
  <a href="https://neural-forge.io"><strong>Neural Forge</strong></a>
</p>

## License

MIT — see [LICENSE](LICENSE).
