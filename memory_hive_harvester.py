#!/usr/bin/env python3
"""Cross-harness memory & X/Twitter harvester + auto-distiller for Memory Hive v4.0.

Stdlib-only. Incrementally mines:
  1. X/Twitter status posts & provenance across Hermes state.db, Factory/Antigravity/
     Codex/Claude session transcripts, Factory mission research, and all 8 skill roots.
  2. Hermes fleet memories (~/.hermes/memories + ~/.hermes/profiles/*/memories).
  3. Command Deck / Vilya memories (~/.command-deck/MEMORY.md + SOUL.md).
  4. High/medium-confidence raw learnings -> learnings/distilled/auto-distilled.md.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import urllib.error
import urllib.request

SECRET_RE = re.compile(
    r"sk-[A-Za-z0-9]{12,}|FAKE_DO_NOT_USE_[A-Za-z0-9_-]+|[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}"
)
X_STATUS_RE = re.compile(
    r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,20})/status/(\d{10,25})",
    re.IGNORECASE,
)
X_HANDLE_RE = re.compile(r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{2,20})(?:[/?#\"'\s)]|$)", re.I)

SKIP_HANDLES = {
    "user", "intent", "home", "search", "explore", "i", "share", "compose",
    "v2", "api", "pricing", "sign", "llms", "gpu", "media", "assets", "our",
    "ai", "guides", "hubs", "developers", "file", "folder", "reference",
    "webhooks", "en", "resources", "tcurnutte614",
}

SKILL_ROOTS = (
    ("agents", Path.home() / ".agents" / "skills"),
    ("factory", Path.home() / ".factory" / "skills"),
    ("hermes", Path.home() / ".hermes" / "skills"),
    ("antigravity-builtin", Path.home() / ".gemini" / "antigravity" / "builtin" / "skills"),
    ("antigravity-plugins", Path.home() / ".gemini" / "config" / "plugins"),
    ("claude", Path.home() / ".claude" / "skills"),
    ("cursor", Path.home() / ".cursor" / "skills"),
    ("codex", Path.home() / ".codex" / "skills"),
)


def _redact(text: str) -> str:
    return SECRET_RE.sub("[REDACTED]", text)


def _write_if_changed(path: Path, content: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if path.read_text(encoding="utf-8", errors="replace") == content:
                return False
        except OSError:
            pass
    path.write_text(content, encoding="utf-8")
    return True


def _clean_snippet(raw: str) -> str:
    txt = _redact(raw)
    txt = txt.replace("\\n", " ").replace('\\"', '"').replace("\\/", "/")
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:220]


def fetch_x_syndication(tweet_id: str, *, timeout: float = 3.0) -> dict[str, str] | None:
    """Fetch public X/Twitter post via syndication endpoint (zero auth)."""
    url = f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token=x"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) MemoryHive/4.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    text = str(data.get("text") or "").strip()
    if not text:
        return None
    user = data.get("user") or {}
    handle = str(user.get("screen_name") or "").strip()
    name = str(user.get("name") or handle).strip()
    created_at = str(data.get("created_at") or "").strip()
    return {"id": tweet_id, "handle": handle, "name": name, "created_at": created_at, "text": text}


def ingest_x_url(hive_root: str | os.PathLike[str], url: str) -> dict[str, object]:
    """Ingest a single X/Twitter URL into hive/learnings/raw/x-intel/."""
    root = Path(hive_root).expanduser().resolve()
    m = X_STATUS_RE.search(url)
    if not m:
        return {"ok": False, "error": f"Could not parse X status ID from: {url}"}
    handle_hint, tid = m.group(1), m.group(2)
    post = fetch_x_syndication(tid, timeout=6.0)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if post:
        handle = post["handle"] or handle_hint
        body_text = _redact(post["text"])
        title = f"X post by @{handle}: {body_text.splitlines()[0][:72]}"
        meta_line = f"Author: {post['name']} (@{handle}) | Created: {post['created_at'] or today}"
    else:
        handle = handle_hint
        body_text = f"Referenced X status: {url} (syndication fetch unavailable; saved link for recall)."
        title = f"X post by @{handle} ({tid})"
        meta_line = f"Author: @{handle}"

    out_dir = root / "learnings" / "raw" / "x-intel"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_handle = re.sub(r"[^a-z0-9_-]", "", handle.lower()) or "x"
    out_path = out_dir / f"{today}-{safe_handle}-{tid}.md"
    content = (
        f"---\n"
        f"date: {today}\n"
        f"agent: x-intel\n"
        f"context: Ingested from {url}\n"
        f"confidence: medium\n"
        f"kind: insight\n"
        f"---\n\n"
        f"# {title}\n\n"
        f"{meta_line}\n"
        f"Source: https://x.com/{handle}/status/{tid}\n\n"
        f"## Content\n\n"
        f"{body_text}\n"
    )
    _write_if_changed(out_path, content)
    return {"ok": True, "path": str(out_path), "handle": handle, "id": tid, "fetched": bool(post)}


def _load_state(state_path: Path) -> dict[str, object]:
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"mtimes": {}, "x_posts": {}}


def _save_state(state_path: Path, state: dict[str, object]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def _harvest_hermes_and_command_deck(root: Path) -> dict[str, bool]:
    changed: dict[str, bool] = {}

    # 1. Hermes Fleet Memory
    hermes_dir = Path.home() / ".hermes"
    sections: list[str] = ["# Hermes Fleet Memory\n\nConsolidated from `~/.hermes/memories/` and `~/.hermes/profiles/*/memories/`.\n"]
    mem_files: list[tuple[str, Path]] = []
    if (hermes_dir / "memories" / "MEMORY.md").is_file():
        mem_files.append(("default", hermes_dir / "memories" / "MEMORY.md"))
    profiles_dir = hermes_dir / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            mp = prof / "memories" / "MEMORY.md"
            if mp.is_file():
                mem_files.append((prof.name, mp))
    for label, mp in mem_files:
        txt = _redact(mp.read_text(encoding="utf-8", errors="replace").strip())
        if txt:
            sections.append(f"## Hermes Profile: {label}\n\n{txt}\n")
    if len(sections) > 1:
        changed["hermes"] = _write_if_changed(root / "knowledge" / "HERMES_FLEET_MEMORY.md", "\n".join(sections))

    # 2. Command Deck / Vilya Memory
    cd_dir = Path.home() / ".command-deck"
    cd_parts: list[str] = ["# Command Deck & Vilya Memory\n\nConsolidated from `~/.command-deck/`.\n"]
    for fname in ("MEMORY.md", "SOUL.md"):
        fp = cd_dir / fname
        if fp.is_file():
            txt = _redact(fp.read_text(encoding="utf-8", errors="replace").strip())
            if txt:
                cd_parts.append(f"## {fname}\n\n{txt}\n")
    if len(cd_parts) > 1:
        changed["command_deck"] = _write_if_changed(root / "knowledge" / "COMMAND_DECK_MEMORY.md", "\n".join(cd_parts))

    return changed


def _harvest_x_intel(root: Path, state: dict[str, object], *, full: bool = False, fetch_limit: int = 12) -> dict[str, int]:
    mtimes: dict[str, int] = state.setdefault("mtimes", {})  # type: ignore[assignment]
    x_posts: dict[str, dict[str, str]] = state.setdefault("x_posts", {})  # type: ignore[assignment]
    if full:
        mtimes.clear()

    # Scan Hermes state.db files
    hermes_dir = Path.home() / ".hermes"
    if hermes_dir.is_dir():
        for dbp in sorted(hermes_dir.glob("**/state.db")):
            key = str(dbp)
            try:
                mt = dbp.stat().st_mtime_ns
            except OSError:
                continue
            if mtimes.get(key) == mt:
                continue
            mtimes[key] = mt
            try:
                con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
                for (tbl,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                    cols = [r[1] for r in con.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
                    for col in cols:
                        if any(k in col.lower() for k in ("content", "text", "message", "body", "prompt")):
                            for (val,) in con.execute(f'SELECT "{col}" FROM "{tbl}" WHERE "{col}" LIKE "%status/%"'):
                                if not isinstance(val, str):
                                    continue
                                for m in X_STATUS_RE.finditer(val):
                                    handle, tid = m.group(1), m.group(2)
                                    if handle.lower() in SKIP_HANDLES:
                                        continue
                                    s = max(0, m.start() - 80)
                                    e = min(len(val), m.end() + 140)
                                    x_posts.setdefault(tid, {
                                        "handle": handle,
                                        "source": f"hermes:{dbp.parent.name}",
                                        "snippet": _clean_snippet(val[s:e]),
                                    })
                con.close()
            except sqlite3.Error:
                pass

    # Scan JSONL transcripts + mission research markdown
    transcript_globs = [
        ("factory", Path.home() / ".factory" / "sessions", "**/*.jsonl"),
        ("antigravity", Path.home() / ".gemini" / "antigravity" / "brain", "**/.system_generated/logs/transcript.jsonl"),
        ("codex", Path.home() / ".codex" / "sessions", "**/*.jsonl"),
        ("claude", Path.home() / ".claude" / "projects", "**/*.jsonl"),
        ("factory-research", Path.home() / ".factory" / "missions", "**/*.md"),
    ]
    for label, base, pat in transcript_globs:
        if not base.is_dir():
            continue
        for fp in base.glob(pat):
            try:
                st = fp.stat()
                if st.st_size > 15_000_000:
                    continue
                key = str(fp)
                if mtimes.get(key) == st.st_mtime_ns:
                    continue
                mtimes[key] = st.st_mtime_ns
                txt = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "/status/" not in txt:
                continue
            for m in X_STATUS_RE.finditer(txt):
                handle, tid = m.group(1), m.group(2)
                if handle.lower() in SKIP_HANDLES:
                    continue
                s = max(0, m.start() - 80)
                e = min(len(txt), m.end() + 140)
                x_posts.setdefault(tid, {
                    "handle": handle,
                    "source": label,
                    "snippet": _clean_snippet(txt[s:e]),
                })

    # Map X-derived skills across all 8 skill roots
    skill_links: list[str] = []
    seen_skills: set[str] = set()
    for label, sroot in SKILL_ROOTS:
        if not sroot.is_dir():
            continue
        for sf in sorted(sroot.rglob("SKILL.md")):
            if any(part in (".archive", "node_modules", ".git") for part in sf.parts):
                continue
            try:
                txt = sf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            handles = [h for h in X_HANDLE_RE.findall(txt) if h.lower() not in SKIP_HANDLES]
            if handles:
                sname = sf.parent.name
                if sname not in seen_skills:
                    seen_skills.add(sname)
                    skill_links.append(f"- **{sname}** (`{sf}`): derived from X @{', @'.join(sorted(set(handles)))}")

    # Fetch up to `fetch_limit` uncached X posts via syndication (fast 2.5s timeout)
    x_intel_dir = root / "learnings" / "raw" / "x-intel"
    existing_ids = {p.stem.rsplit("-", 1)[-1] for p in x_intel_dir.glob("*.md")} if x_intel_dir.is_dir() else set()
    fetched = 0
    for tid, info in sorted(x_posts.items(), reverse=True):
        if fetched >= fetch_limit:
            break
        if tid in existing_ids:
            continue
        handle = info["handle"]
        # Prioritize user-requested / high-signal sources (antigravity, hermes, extract-taste/design)
        if info["source"] not in ("antigravity", "factory") and not info["source"].startswith("hermes:"):
            continue
        res = ingest_x_url(root, f"https://x.com/{handle}/status/{tid}")
        if res.get("ok"):
            fetched += 1
            existing_ids.add(tid)

    # Write consolidated X_INTEL_AND_SKILLS.md
    lines = [
        "# X / Twitter Intel, Skills & Mined Posts\n",
        f"Automatically harvested from local skills, Factory mission research, and {len(x_posts)} unique X status posts across session transcripts.\n",
        "## Skills Derived From X Creators\n",
        *sorted(skill_links),
        "\n## Mined X Status Posts Across Sessions\n",
    ]
    for tid, info in sorted(x_posts.items(), key=lambda kv: (kv[1]["handle"].lower(), kv[0])):
        lines.append(f"- **@{info['handle']}** (`{info['source']}`) — https://x.com/{info['handle']}/status/{tid} — {info['snippet']}")

    _write_if_changed(root / "knowledge" / "X_INTEL_AND_SKILLS.md", "\n".join(lines) + "\n")
    return {"x_posts_total": len(x_posts), "x_fetched_now": fetched, "x_skills": len(skill_links)}


def _auto_distill(root: Path) -> int:
    raw_root = root / "learnings" / "raw"
    if not raw_root.is_dir():
        return 0
    entries: list[tuple[str, str, str, str]] = []
    seen_titles: set[str] = set()
    for fp in sorted(raw_root.rglob("*.md"), reverse=True):
        if "settle-lean" in fp.name:
            continue
        try:
            txt = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        conf = "low"
        kind = "pattern"
        date = fp.name[:10]
        title = ""
        for ln in txt.splitlines()[:40]:
            s = ln.strip()
            if s.startswith("confidence:"):
                conf = s.split(":", 1)[1].strip().lower()
            elif s.startswith("kind:"):
                kind = s.split(":", 1)[1].strip().lower()
            elif s.startswith("# ") and not title:
                title = s[2:].strip()
        if not title:
            continue
        norm = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        if norm in seen_titles:
            continue
        if conf in ("high", "medium") or len(entries) < 60:
            seen_titles.add(norm)
            rel = fp.relative_to(root).as_posix()
            entries.append((date, kind, title, rel))
        if len(entries) >= 120:
            break

    out_lines = [
        "# Auto-Distilled Hive Learnings\n",
        "Continuously distilled from high/medium-confidence and recent raw learnings.\n",
    ]
    for date, kind, title, rel in entries:
        out_lines.append(f"- [{date}] **({kind})** {title} — `{rel}`")
    _write_if_changed(root / "learnings" / "distilled" / "auto-distilled.md", "\n".join(out_lines) + "\n")
    return len(entries)


def harvest_all(hive_root: str | os.PathLike[str], *, full: bool = False) -> dict[str, object]:
    root = Path(hive_root).expanduser().resolve()
    state_path = root / ".hivecode" / "harvester_state.json"
    state = _load_state(state_path)
    mem_res = _harvest_hermes_and_command_deck(root)
    x_res = _harvest_x_intel(root, state, full=full)
    distilled_count = _auto_distill(root)
    _save_state(state_path, state)
    return {"ok": True, **mem_res, **x_res, "distilled_entries": distilled_count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memory_hive_harvester")
    sub = parser.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("harvest")
    h.add_argument("--hive", default=os.environ.get("MEMORY_HIVE_DIR") or str(Path.home() / ".memory-hive" / "hive"))
    h.add_argument("--full", action="store_true")

    ix = sub.add_parser("ingest-x")
    ix.add_argument("url")
    ix.add_argument("--hive", default=os.environ.get("MEMORY_HIVE_DIR") or str(Path.home() / ".memory-hive" / "hive"))

    ns = parser.parse_args(argv)
    if ns.cmd == "harvest":
        print(json.dumps(harvest_all(ns.hive, full=ns.full), sort_keys=True))
        return 0
    if ns.cmd == "ingest-x":
        res = ingest_x_url(ns.hive, ns.url)
        print(json.dumps(res, sort_keys=True))
        return 0 if res.get("ok") else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
