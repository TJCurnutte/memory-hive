#!/usr/bin/env python3
"""Memory Hive MCP server — stdio JSON-RPC, stdlib only.

Exposes the hive to any MCP client (Claude Desktop/Code, Cursor, Goose,
Copilot, ...) the way `memory-hive guide` exposes it to any shell: the
client gets native memory tools with no boot block at all.

Tools mirror the ask/create split popularized by ambient-memory products:
  ask_hive     ranked, cited retrieval (HyperRecall; falls back to query)
  hive_log     task-end ritual step 1 — dated line in the agent's silo log
  hive_learn   lint-valid raw learning in the agent's shared-pool subdir
  hive_capture ambient workstream event into hive/raw/<source>/
  hive_guide   the platform-neutral operating guide (optionally one topic)

Protocol: MCP over stdio, newline-delimited JSON-RPC 2.0. No third-party
imports — the same dependency envelope as HyperRecall (python3 only).
"""

import datetime
import json
import os
import re
import subprocess
import sys
import time

SERVER_VERSION = "1.0"
FALLBACK_PROTOCOL = "2024-11-05"


def install_dir():
    env = os.environ.get("MEMORY_HIVE_DIR")
    if env and os.path.isfile(os.path.join(env, "memory-hive")):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.isfile(os.path.join(here, "memory-hive")):
        return here
    return os.path.expanduser("~/.memory-hive")


INSTALL_DIR = install_dir()
CLI = os.path.join(INSTALL_DIR, "memory-hive")

import importlib

_RECALL_MOD = None
_RECALL_MTIME = 0.0
_HARVESTER_MOD = None
_HARVESTER_MTIME = 0.0
_LAST_UPDATE_CHECK = 0.0

# Log filtering, rotation, and slug sanitization live in memory_hive_recall.py (single source of truth).


def _get_recall_module():
    """Lazy-load memory_hive_recall in-process and hot-reload when updated on disk."""
    global _RECALL_MOD, _RECALL_MTIME
    mod_path = os.path.join(INSTALL_DIR, "memory_hive_recall.py")
    try:
        mtime = os.path.getmtime(mod_path)
    except OSError:
        mtime = 0.0
    if _RECALL_MOD is not None:
        if mtime <= _RECALL_MTIME:
            return _RECALL_MOD
        _RECALL_MOD = importlib.reload(_RECALL_MOD)
        _RECALL_MTIME = mtime
        return _RECALL_MOD
    if INSTALL_DIR not in sys.path:
        sys.path.insert(0, INSTALL_DIR)
    import memory_hive_recall  # noqa: E402

    _RECALL_MOD = memory_hive_recall
    _RECALL_MTIME = mtime
    return _RECALL_MOD


def _get_harvester_module():
    """Lazy-load memory_hive_harvester in-process and hot-reload when updated on disk."""
    global _HARVESTER_MOD, _HARVESTER_MTIME
    mod_path = os.path.join(INSTALL_DIR, "memory_hive_harvester.py")
    try:
        mtime = os.path.getmtime(mod_path)
    except OSError:
        mtime = 0.0
    if _HARVESTER_MOD is not None:
        if mtime <= _HARVESTER_MTIME:
            return _HARVESTER_MOD
        _HARVESTER_MOD = importlib.reload(_HARVESTER_MOD)
        _HARVESTER_MTIME = mtime
        return _HARVESTER_MOD
    if INSTALL_DIR not in sys.path:
        sys.path.insert(0, INSTALL_DIR)
    import memory_hive_harvester  # noqa: E402

    _HARVESTER_MOD = memory_hive_harvester
    _HARVESTER_MTIME = mtime
    return _HARVESTER_MOD


def _trigger_sync_bg():
    """Optional background sync — disabled by default so launchd owns periodic git sync."""
    if os.environ.get("MEMORY_HIVE_AUTO_SYNC") != "1":
        return
    if not os.path.isdir(os.path.join(HIVE_DIR, ".git")):
        return
    try:
        subprocess.Popen(
            ["sh", CLI, "sync", "now"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env={**os.environ, "MEMORY_HIVE_DIR": INSTALL_DIR},
        )
    except Exception:
        pass


def _sanitize_name(raw):
    try:
        return _get_recall_module().sanitize_name(str(raw))
    except Exception:
        s = re.sub(r"[^a-z0-9-]+", "-", str(raw).strip().lower())
        return re.sub(r"-{2,}", "-", s).strip("-")[:32]


def run_cli(args, stdin_text=None):
    """Run a memory-hive verb; return (ok, combined_output)."""
    try:
        proc = subprocess.run(
            ["sh", CLI] + args,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "MEMORY_HIVE_DIR": INSTALL_DIR},
        )
    except Exception as exc:  # missing CLI, timeout, ...
        return False, "memory-hive CLI failed to run: %s" % exc
    out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    return proc.returncode == 0, out.strip() or "(no output)"


TOOLS = [
    {
        "name": "ask_hive",
        "description": (
            "Query Memory Hive for ranked, cited memories (decisions, X/Twitter "
            "intel, Hermes/Command Deck context, bug fixes, preferences) AND "
            "matching installed skills (SKILL.md paths across all harnesses). "
            "Call proactively at the start of non-trivial tasks or whenever "
            "prior work, X posts, or specialized skills may apply."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "Natural-language question, task description, or search terms.",
                },
                "for_agent": {
                    "type": "string",
                    "description": (
                        "Optional agent silo to scope recall to (e.g. \"main\"). "
                        "Must match a directory under hive/agents/."
                    ),
                },
                "max_tokens": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Optional token budget. When set, returns a token-budgeted "
                        "hydration bundle (same output as `memory-hive recall bundle`) "
                        "instead of the top-5 recall list."
                    ),
                },
            },
            "required": ["question"],
        },
    },
    {
        "name": "hive_ingest_x",
        "description": (
            "Ingest an X/Twitter post URL into Memory Hive (zero-auth via "
            "syndication) as a searchable learning card."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Full x.com or twitter.com status URL.",
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "hive_log",
        "description": (
            "Memory Hive task-end ritual step 1: append a dated one-line "
            "summary of what was just done to the agent's silo log. Call at "
            "the end of any non-trivial task."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "what": {
                    "type": "string",
                    "description": "What was done, one line.",
                },
                "agent": {
                    "type": "string",
                    "description": "Agent id (default: main).",
                },
                "force": {
                    "type": "boolean",
                    "description": "Write even if text looks like a quiet/no-op cron heartbeat.",
                },
            },
            "required": ["what"],
        },
    },
    {
        "name": "hive_learn",
        "description": (
            "Write a reusable lesson to Memory Hive's shared pool as a "
            "lint-valid raw learning. Use when a lesson generalizes beyond "
            "the current agent — like a smart checkpoint other agents can "
            "build on."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rule": {
                    "type": "string",
                    "description": "The generalizable rule, stated imperatively.",
                },
                "context": {
                    "type": "string",
                    "description": "One line: where this came up.",
                },
                "kind": {
                    "type": "string",
                    "enum": ["pattern", "win", "mistake", "insight"],
                    "description": "Kind of lesson (default: pattern).",
                },
                "confidence": {
                    "type": "string",
                    "enum": ["low", "medium", "high"],
                    "description": "Confidence (default: low for new observations).",
                },
                "body": {
                    "type": "string",
                    "description": "Optional markdown body (what happened / rule).",
                },
                "agent": {
                    "type": "string",
                    "description": "Agent id (default: main).",
                },
            },
            "required": ["rule", "context"],
        },
    },
    {
        "name": "hive_capture",
        "description": (
            "Capture an ambient workstream event (timestamped) into Memory "
            "Hive's raw stream — meetings, decisions in chat, things worth "
            "remembering that aren't a finished lesson yet."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event": {
                    "type": "string",
                    "description": "The event text, one line.",
                },
                "source": {
                    "type": "string",
                    "description": "Stream name under hive/raw/ (default: sessions).",
                },
                "agent": {
                    "type": "string",
                    "description": "Agent id tag (default: main).",
                },
            },
            "required": ["event"],
        },
    },
    {
        "name": "hive_guide",
        "description": (
            "Print Memory Hive's operating guide (paths, hydrate/retrieve/"
            "write-back workflows, lane rules, curation). Optional topic: "
            "paths|id|hydrate|retrieve|write|lanes|curate|health."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "Optional single section to print.",
                },
            },
        },
    },
]


def call_tool(name, args):
    if name == "ask_hive":
        q = args.get("question")
        if not q:
            return False, "missing required parameter: question"
        for_agent = args.get("for_agent")
        if for_agent is not None:
            if not isinstance(for_agent, str) or not for_agent.strip():
                return False, "invalid parameter: for_agent must be a non-empty string"
            for_agent = for_agent.strip()
            if not os.path.isdir(os.path.join(HIVE_DIR, "agents", for_agent)):
                return False, ("invalid parameter: for_agent: unknown agent silo: %s"
                               " (try: memory-hive list)" % for_agent)
        max_tokens = args.get("max_tokens")
        if max_tokens is not None:
            if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
                return False, "invalid parameter: max_tokens must be a positive integer"
            max_tokens = int(max_tokens)
        idx_path = os.path.join(HIVE_DIR, ".hivecode", "index.sqlite")
        if os.path.isfile(idx_path):
            try:
                global _LAST_UPDATE_CHECK
                recall_mod = _get_recall_module()
                now = time.monotonic()
                if now - _LAST_UPDATE_CHECK > 15.0:
                    _LAST_UPDATE_CHECK = now
                    recall_mod.update_index(HIVE_DIR)
                if max_tokens is not None:
                    bundle_payload = recall_mod.bundle_json(HIVE_DIR, q, max_tokens=max_tokens,
                                                           for_agent=for_agent, cache=True)
                    return True, str(bundle_payload.get("text") or "")
                payload = recall_mod.query_json(HIVE_DIR, q, for_agent=for_agent)
                lines = []
                skills = payload.get("matched_skills") or []
                if skills:
                    lines.append("## Matching Skills (read SKILL.md when relevant)")
                    for sk in skills:
                        desc = str(sk.get("description") or "")[:140]
                        lines.append(f"- **{sk['name']}** (`{sk['rel_path']}`) — {desc}")
                    lines.append("")
                results = payload.get("results") or []
                lines.append("## Recalled Hive Memories")
                if not results:
                    lines.append("(no matching memories found)")
                else:
                    for r in results:
                        cit = r.get("citation") or {}
                        loc = f"{cit.get('rel_path', '?')}:{cit.get('start_line', 0)}-{cit.get('end_line', 0)}"
                        snip = str(r.get("snippet") or "").strip()
                        lines.append(f"- **[{r.get('code', '')}]** `{loc}` (score {r.get('score', 0)})\n  {snip}")
                return True, "\n".join(lines)
            except Exception:
                pass
        if max_tokens is not None:
            cmd = ["recall", "bundle", q, "--max-tokens", str(max_tokens), "--cache"]
            if for_agent:
                cmd += ["--for-agent", for_agent]
            return run_cli(cmd)
        ok, out = run_cli(["recall", q, "--for-agent", for_agent] if for_agent
                          else ["recall", q])
        if not ok:
            ok, out = run_cli(["query", q])
            if ok:
                out = "[fallback: query]\n" + out
        return ok, out
    if name == "hive_ingest_x":
        url = args.get("url")
        if not url:
            return False, "missing required parameter: url"
        try:
            harv = _get_harvester_module()
            res = harv.ingest_x_url(HIVE_DIR, url)
            if res.get("ok"):
                try:
                    _get_recall_module().update_index(HIVE_DIR)
                except Exception:
                    pass
                _trigger_sync_bg()
                return True, json.dumps(res, sort_keys=True)
            return False, str(res.get("error") or "ingest failed")
        except Exception:
            return run_cli(["ingest-x", url])
    if name == "hive_log":
        what = args.get("what")
        if not what:
            return False, "missing required parameter: what"
        force = bool(args.get("force"))
        agent = args.get("agent") or os.environ.get("MEMORY_HIVE_AGENT_ID") or "main"
        try:
            ok, msg = _get_recall_module().append_silo_log(HIVE_DIR, agent, str(what), force=force)
            if ok and not msg.startswith("skipped "):
                _trigger_sync_bg()
            return ok, msg
        except Exception:
            pass
        cmd = ["log", what]
        if force:
            cmd.append("--force")
        if args.get("agent"):
            cmd += ["--agent", args["agent"]]
        return run_cli(cmd)
    if name == "hive_learn":
        rule = args.get("rule")
        context = args.get("context")
        if not rule:
            return False, "missing required parameter: rule"
        if not context:
            return False, "missing required parameter: context"
        cmd = ["learn", rule, "--context", context]
        if args.get("kind"):
            cmd += ["--kind", args["kind"]]
        if args.get("confidence"):
            cmd += ["--confidence", args["confidence"]]
        if args.get("agent"):
            cmd += ["--agent", args["agent"]]
        if args.get("body"):
            cmd += ["--body", "-"]
            return run_cli(cmd, stdin_text=args["body"])
        return run_cli(cmd)
    if name == "hive_capture":
        event = args.get("event")
        if not event:
            return False, "missing required parameter: event"
        agent = args.get("agent") or os.environ.get("MEMORY_HIVE_AGENT_ID") or "main"
        source = _sanitize_name(args.get("source") or "sessions")
        if source and os.path.isdir(HIVE_DIR):
            try:
                now = datetime.datetime.now()
                today = now.strftime("%Y-%m-%d")
                hm = now.strftime("%H:%M")
                raw_dir = os.path.join(HIVE_DIR, "raw", source)
                os.makedirs(raw_dir, exist_ok=True)
                fpath = os.path.join(raw_dir, f"{today}.md")
                if not os.path.isfile(fpath):
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(f"# Workstream — {source} — {today}\n\n")
                line = f"- {hm} — [{agent}] {event}"
                with open(fpath, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                _trigger_sync_bg()
                return True, f"captured: {line}\n  -> {fpath}"
            except Exception:
                pass
        cmd = ["capture", event]
        if args.get("source"):
            cmd += ["--source", args["source"]]
        if args.get("agent"):
            cmd += ["--agent", args["agent"]]
        return run_cli(cmd)
    if name == "hive_guide":
        cmd = ["guide"]
        if args.get("topic"):
            cmd.append(args["topic"])
        return run_cli(cmd)
    return False, "unknown tool: %s" % name


HIVE_DIR = os.path.join(INSTALL_DIR, "hive")


def list_resources():
    """Hive canon as MCP resources: index, rendered guide, knowledge and
    distilled learnings. Scanned fresh per call so curator promotions show
    up without restarting the server."""
    res = [
        {
            "uri": "hive://index",
            "name": "Hive index",
            "description": "Boot entrypoint and global hive state.",
            "mimeType": "text/markdown",
        },
        {
            "uri": "hive://guide",
            "name": "Operating guide",
            "description": "How agents hydrate, retrieve, write back, and curate.",
            "mimeType": "text/markdown",
        },
    ]
    for sub, prefix in (("knowledge", "hive://knowledge/"),
                        ("learnings/distilled", "hive://distilled/")):
        d = os.path.join(HIVE_DIR, sub)
        try:
            names = sorted(os.listdir(d))
        except Exception:
            continue
        for n in names:
            if not n.endswith(".md"):
                continue
            res.append({
                "uri": prefix + n,
                "name": "%s/%s" % (sub, n),
                "description": "Curated shared hive content.",
                "mimeType": "text/markdown",
            })
    return res


def read_resource(uri):
    """Resolve a registered uri to text. Only uris produced by
    list_resources are readable — no path traversal surface."""
    if uri == "hive://index":
        path = os.path.join(HIVE_DIR, "index.md")
    elif uri == "hive://guide":
        ok, out = run_cli(["guide"])
        if not ok:
            raise ValueError("guide unavailable: %s" % out)
        return out
    elif uri.startswith("hive://knowledge/"):
        name = os.path.basename(uri[len("hive://knowledge/"):])
        path = os.path.join(HIVE_DIR, "knowledge", name)
        if not os.path.abspath(path).startswith(os.path.abspath(HIVE_DIR)):
            raise ValueError("invalid resource path")
    elif uri.startswith("hive://distilled/"):
        name = os.path.basename(uri[len("hive://distilled/"):])
        path = os.path.join(HIVE_DIR, "learnings", "distilled", name)
        if not os.path.abspath(path).startswith(os.path.abspath(HIVE_DIR)):
            raise ValueError("invalid resource path")
    else:
        raise ValueError("unknown resource: %s" % uri)
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


_SELF_PATH = os.path.abspath(__file__)
try:
    _SELF_MTIME = os.path.getmtime(_SELF_PATH)
except OSError:
    _SELF_MTIME = 0.0


def _next_rpc_line():
    pending = os.environ.pop("_MH_PENDING_RPC", None)
    if pending is not None:
        return pending
    raw = sys.stdin.buffer.readline()
    if not raw:
        return None
    return raw.decode("utf-8", errors="replace")


def main():
    while True:
        raw_line = _next_rpc_line()
        if raw_line is None:
            break
        line = raw_line.strip()
        if not line:
            continue
        # Lossless self-exec reload when memory_hive_mcp.py itself is updated on disk
        try:
            cur_mtime = os.path.getmtime(_SELF_PATH)
            if _SELF_MTIME and cur_mtime > _SELF_MTIME:
                os.environ["_MH_PENDING_RPC"] = line
                os.execv(sys.executable, [sys.executable, _SELF_PATH])
        except OSError:
            pass
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(msg, dict):
            continue
        msg_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if msg_id is None:
            continue  # notification — nothing to answer

        try:
            if method == "initialize":
                proto = params.get("protocolVersion") or FALLBACK_PROTOCOL
                reply(msg_id, {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {
                        "name": "memory-hive",
                        "version": SERVER_VERSION,
                    },
                })
            elif method == "ping":
                reply(msg_id, {})
            elif method == "tools/list":
                reply(msg_id, {"tools": TOOLS})
            elif method == "resources/list":
                reply(msg_id, {"resources": list_resources()})
            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                try:
                    text = read_resource(uri)
                    reply(msg_id, {"contents": [{
                        "uri": uri,
                        "mimeType": "text/markdown",
                        "text": text,
                    }]})
                except Exception as exc:
                    reply(msg_id, error={
                        "code": -32602,
                        "message": str(exc),
                    })
            elif method == "tools/call":
                name = params.get("name", "")
                args = params.get("arguments") or {}
                ok, out = call_tool(name, args)
                reply(msg_id, {
                    "content": [{"type": "text", "text": out}],
                    "isError": not ok,
                })
            else:
                reply(msg_id, error={
                    "code": -32601,
                    "message": "method not found: %s" % method,
                })
        except Exception as exc:
            reply(msg_id, error={"code": -32603, "message": str(exc)})


if __name__ == "__main__":
    main()
