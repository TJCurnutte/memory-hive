#!/usr/bin/env python3
"""Shared stop-hook evaluator for the Claude Code and Cursor/Codex hooks.

One policy for every harness: nudge once per session, only when the session
was substantive and nothing was written to the agent's log during it. The two
shell hooks are thin wrappers that pick the response envelope:

    claude  -> {"decision": "block", "reason": ...}
    cursor  -> {"followup_message": ...}
"""

import itertools
import json
import os
import sys
import time

# A session shorter than this is Q&A, not work that owes the hive a line.
MIN_TRANSCRIPT_LINES = 45
# A log touched this recently is treated as already logged this session.
FRESH_LOG_SECONDS = 1200


def main() -> int:
    if os.environ.get("MEMORY_HIVE_HOOKS_DISABLE") == "1":
        return 0
    envelope = sys.argv[1] if len(sys.argv) > 1 else "claude"
    install_dir = os.environ.get("MEMORY_HIVE_DIR") or os.path.expanduser("~/.memory-hive")
    agent = os.environ.get("MEMORY_HIVE_AGENT_ID") or "main"
    log_path = os.path.join(install_dir, "hive", "agents", agent, "log.md")
    if not os.path.isfile(log_path):
        return 0

    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    if payload.get("stop_hook_active") or payload.get("loop_count"):
        return 0
    if envelope == "cursor" and payload.get("status") not in (None, "completed"):
        return 0

    transcript = payload.get("transcript_path") or ""
    try:
        st_tr = os.stat(transcript)
        with open(transcript, encoding="utf-8", errors="replace") as f:
            if sum(1 for _ in itertools.islice(f, MIN_TRANSCRIPT_LINES)) < MIN_TRANSCRIPT_LINES:
                return 0
    except Exception:
        return 0

    try:
        log_mtime = os.path.getmtime(log_path)
        birth = getattr(st_tr, "st_birthtime", st_tr.st_ctime)
        if log_mtime >= birth or (time.time() - log_mtime) < FRESH_LOG_SECONDS:
            return 0
    except Exception:
        return 0

    msg = (
        f"If this session made substantive code/ops changes, log one line via "
        f"`sh {install_dir}/memory-hive log --agent {agent} \"<outcome>\"` "
        f"(and `memory-hive learn` if a reusable rule emerged). If this was read-only "
        f"Q&A, audit, or a quiet pass, finish directly without logging."
    )
    if envelope == "cursor":
        print(json.dumps({"followup_message": msg}))
    else:
        print(json.dumps({"decision": "block", "reason": msg}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
