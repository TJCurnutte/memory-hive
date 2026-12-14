<p align="center">
  <a href="https://hive.neural-forge.io">
    <img alt="Memory Hive" src="assets/hive-mark-neon.svg" width="150">
  </a>
</p>

<h1 align="center">Memory Hive</h1>

<p align="center">
  <strong>One shared local memory for all your AI tools.</strong>
</p>

<p align="center">
  <a href="https://hive.neural-forge.io"><img alt="Website: hive.neural-forge.io" src="https://img.shields.io/badge/site-hive.neural--forge.io-8d6cff"></a>
  <img alt="Version: 4.0.0" src="https://img.shields.io/badge/version-v4.0.0-2ee6ff">
  <a href="https://github.com/TJCurnutte/memory-hive/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/TJCurnutte/memory-hive/ci.yml?branch=main&label=CI&color=39f5a8"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-ff5ca8"></a>
</p>

---

### Install it once.
Memory Hive runs quietly in the background. Your tools—Antigravity, Factory, Claude Code, Cursor, Codex, Hermes, and any MCP client—pick up where you left off without daily commands.

### Switch computers. Keep your place.
Changes sync automatically through your private GitHub repository. Work on your laptop and your desktop knows what changed.

---

## Set up Memory Hive

### Step 1 — First computer
```sh
curl -fsSL https://hive.neural-forge.io/install.sh | sh
memory-hive onboard
```
*Keep the private repository URL from setup.*

### Step 2 — Every other computer
```sh
curl -fsSL https://hive.neural-forge.io/install.sh | sh
memory-hive join <your-private-repo-url>
```
*Replace `<your-private-repo-url>` with the URL from Step 1.*

---

## What happens under the hood (v4.0)

* **Unified Memory + Skill Recall (~13 ms):** Every MCP `ask_hive` call returns ranked, cited Markdown memories **and** matching installed `SKILL.md` paths across all your harnesses.
* **Automatic Background Harvester & Auto-Distiller:** Incrementally indexes cross-harness memories, X/Twitter posts & skill provenance (`memory-hive ingest-x <url>`), and distills high-signal learnings automatically.
* **Private Git Sync (`merge=union`):** Plain Markdown lives in `~/.memory-hive/hive/` and syncs via your private GitHub repo every 5 minutes and immediately after writes. Derived SQLite FTS5 indexes stay local.
* **Zero cloud lock-in:** POSIX shell + Python 3 stdlib + SQLite.

```text
~/.memory-hive/
├── hive/
│   ├── agents/<name>/        # private agent silos (log, memory, context)
│   ├── learnings/raw/        # raw per-agent & X/Twitter lessons
│   ├── learnings/distilled/  # auto-distilled shared rules
│   ├── knowledge/            # shared facts, X intel, fleet memory
│   ├── machines/             # live presence per synced computer
│   └── .hivecode/            # local SQLite FTS5/SimHash index (gitignored)
├── memory-hive               # CLI (onboard, join, machines, harvest, ingest-x)
├── memory_hive_mcp.py        # in-process stdio MCP server
├── memory_hive_recall.py     # HyperRecall SQLite FTS5 + skill router
└── memory_hive_harvester.py  # cross-harness & X/Twitter harvester
```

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
