#!/usr/bin/env python3
"""Cross-harness reference & X/Twitter bookmark harvester for Memory Hive.

Stdlib-only. Explicitly quarantines harvested ambient/X dumps under hive/raw/
(never writing directly to curated knowledge/ or learnings/distilled/ so C3
lane rules and 2.6x authority rankings remain unpolluted).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request

SECRET_RE = re.compile(
    r"sk-[A-Za-z0-9]{12,}|FAKE_DO_NOT_USE_[A-Za-z0-9_-]+|[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}"
)
X_STATUS_RE = re.compile(
    r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,20})/status/(\d{15,22})\b",
    re.IGNORECASE,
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


def fetch_x_syndication(tweet_id: str, *, timeout: float = 4.0) -> dict[str, str] | None:
    """Fetch public X/Twitter post via syndication endpoint (zero auth)."""
    url = f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token=x"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) MemoryHive/4.1"},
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
    """Ingest a single X/Twitter URL into hive/raw/x-bookmarks/ (kind='other')."""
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

    out_dir = root / "raw" / "x-bookmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_handle = re.sub(r"[^a-z0-9_-]", "", handle.lower()) or "x"
    out_path = out_dir / f"{today}-{safe_handle}-{tid}.md"
    content = (
        f"# {title}\n\n"
        f"{meta_line}\n"
        f"Source: https://x.com/{handle}/status/{tid}\n\n"
        f"{body_text}\n"
    )
    _write_if_changed(out_path, content)
    return {"ok": True, "path": str(out_path), "handle": handle, "id": tid, "fetched": bool(post)}


def _harvest_hermes_and_command_deck(root: Path) -> dict[str, bool]:
    changed: dict[str, bool] = {}
    out_dir = root / "raw" / "harvester"

    hermes_dir = Path.home() / ".hermes"
    sections: list[str] = ["# Hermes Fleet Memory\n"]
    profiles_dir = hermes_dir / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            mp = prof / "memories" / "MEMORY.md"
            if mp.is_file():
                raw = mp.read_text(encoding="utf-8", errors="replace")
                cleaned = re.sub(r"<!-- memory-hive:start -->.*?<!-- memory-hive:end -->\s*", "", raw, flags=re.S).strip()
                txt = _redact(cleaned)
                if txt:
                    sections.append(f"## Hermes Profile: {prof.name}\n\n{txt}\n")
    if len(sections) > 1:
        changed["hermes"] = _write_if_changed(out_dir / "HERMES_FLEET_MEMORY.md", "\n".join(sections))

    cd_dir = Path.home() / ".command-deck"
    cd_parts: list[str] = ["# Command Deck & Vilya Memory\n"]
    for fname in ("MEMORY.md", "SOUL.md"):
        fp = cd_dir / fname
        if fp.is_file():
            txt = _redact(fp.read_text(encoding="utf-8", errors="replace").strip())
            if txt:
                cd_parts.append(f"## {fname}\n\n{txt}\n")
    if len(cd_parts) > 1:
        changed["command_deck"] = _write_if_changed(out_dir / "COMMAND_DECK_MEMORY.md", "\n".join(cd_parts))

    return changed


def harvest_all(hive_root: str | os.PathLike[str], *, full: bool = False) -> dict[str, object]:
    root = Path(hive_root).expanduser().resolve()
    mem_res = _harvest_hermes_and_command_deck(root)
    return {"ok": True, **mem_res, "note": "ambient transcript X scraping disabled; use ingest-x for explicit bookmarks"}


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
