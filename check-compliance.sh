#!/bin/sh
# Memory Hive: fast O(N) compliance / drift detector.
#
# Read-only check across active (non-archived) agent silos and shared hive dirs.
# Usage:
#   sh check-compliance.sh [agent-id] [--since <duration>]

SCRIPT_NAME="$(basename "$0")"
AGENT_ARG=""
SINCE_ARG="24h"

usage() {
    cat >&2 <<USAGE_EOF
Usage: sh ${SCRIPT_NAME} [agent-id] [--since <duration>]
  agent-id       Optional. If omitted, every active agent silo is checked.
  --since VAL    Lookback window (s,m,h,d,w; default: 24h).
USAGE_EOF
    exit 2
}

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage ;;
        --since) shift; [ $# -gt 0 ] || usage; SINCE_ARG="$1"; shift ;;
        --since=*) SINCE_ARG="${1#--since=}"; shift ;;
        --*) printf 'Unknown flag: %s\n' "$1" >&2; usage ;;
        *)
            if [ -z "$AGENT_ARG" ]; then AGENT_ARG="$1"; else printf 'Too many args: %s\n' "$1" >&2; usage; fi
            shift ;;
    esac
done

_num="$(printf '%s' "$SINCE_ARG" | sed -n 's/^\([0-9][0-9]*\)[smhdw]\{0,1\}$/\1/p')"
_unit="$(printf '%s' "$SINCE_ARG" | sed -n 's/^[0-9][0-9]*\([smhdw]\{0,1\}\)$/\1/p')"
[ -n "$_num" ] || { printf 'Invalid --since value: %s\n' "$SINCE_ARG" >&2; exit 2; }
case "$_unit" in
    ""|s) SINCE_SECONDS="$_num" ;;
    m)    SINCE_SECONDS="$(( _num * 60 ))" ;;
    h)    SINCE_SECONDS="$(( _num * 3600 ))" ;;
    d)    SINCE_SECONDS="$(( _num * 86400 ))" ;;
    w)    SINCE_SECONDS="$(( _num * 604800 ))" ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)"
if [ -n "${MEMORY_HIVE_DIR:-}" ]; then
    INSTALL_DIR="$MEMORY_HIVE_DIR"
elif [ -n "$SCRIPT_DIR" ] && [ -d "$SCRIPT_DIR/hive" ]; then
    INSTALL_DIR="$SCRIPT_DIR"
else
    INSTALL_DIR="$HOME/.memory-hive"
fi

HIVE_DIR="$INSTALL_DIR/hive"
[ -d "$HIVE_DIR" ] || { printf 'ERROR: Memory Hive not installed at %s\n' "$INSTALL_DIR" >&2; exit 2; }

exec python3 - "$INSTALL_DIR" "$HIVE_DIR" "$AGENT_ARG" "$SINCE_ARG" "$SINCE_SECONDS" <<'PY_COMP'
import os, re, sys, time
from pathlib import Path

install_dir, hive_str, agent_arg, since_arg, since_sec = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
hive = Path(hive_str)
agents_dir = hive / "agents"
raw_dir = hive / "learnings" / "raw"
tty = sys.stdout.isatty()
BOLD = "\033[1m" if tty else ""
GREEN = "\033[32m" if tty else ""
YELLOW = "\033[33m" if tty else ""
RED = "\033[31m" if tty else ""
RESET = "\033[0m" if tty else ""
PASS = f"{GREEN}✓{RESET}"
WARN = f"{YELLOW}⚠{RESET}"
FAIL = f"{RED}✗{RESET}"

now = time.time()
win_start = now - since_sec

def human_age(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 60: return f"{sec}s ago"
    if sec < 3600: return f"{sec // 60}m ago"
    if sec < 86400: return f"{sec // 3600}h ago"
    if sec < 604800: return f"{sec // 86400}d ago"
    return f"{sec // 604800}w ago"

if agent_arg:
    target = agents_dir / agent_arg
    if not target.is_dir():
        print(f"ERROR: unknown agent silo: {agent_arg}", file=sys.stderr)
        sys.exit(2)
    silos = [target]
else:
    silos = [d for d in sorted(agents_dir.iterdir()) if d.is_dir() and not d.name.startswith(("_", "."))] if agents_dir.is_dir() else []

malformed_by_agent = {}
global_orphans = 0
if raw_dir.is_dir():
    for lf in raw_dir.rglob("*.md"):
        txt = lf.read_text(encoding="utf-8", errors="replace")
        m_fm = re.match(r"^---\s*\n(.*?)\n---", txt, re.S)
        if not m_fm:
            global_orphans += 1
            continue
        fm = m_fm.group(1)
        m_ag = re.search(r"^agent:\s*(\S+)", fm, re.M)
        m_dt = re.search(r"^date:\s*\d{4}-\d{2}-\d{2}", fm, re.M)
        if not m_ag or not m_dt:
            if m_ag:
                ag_val = m_ag.group(1).strip("'\"")
                malformed_by_agent[ag_val] = malformed_by_agent.get(ag_val, 0) + 1
            else:
                global_orphans += 1

DATE_LINE_RE = re.compile(r"^(?:[-*]\s+|##\s+)?20\d{2}-[01]\d-[0-3]\d\b", re.M)
BULLET_RE = re.compile(r"^- .+", re.M)

print(f"{BOLD}Memory Hive compliance report{RESET}")
print(f"Install dir: {install_dir}")
print(f"Lookback:    {since_arg}")
print("─────────────────────────────")

violations = 0
warnings = 0

for s in silos:
    aid = s.name
    print(f"\n{BOLD}{aid}{RESET}")
    log_p = s / "log.md"
    mem_p = s / "memory.md"
    ctx_p = s / "context.md"

    if not log_p.is_file():
        print(f"  C1 log recency       {FAIL} no log.md found")
        violations += 1
    else:
        mt = log_p.stat().st_mtime
        if mt >= win_start:
            print(f"  C1 log recency       {PASS} last modified {human_age(now - mt)}")
        else:
            print(f"  C1 log recency       {WARN} last modified {human_age(now - mt)} (outside {since_arg} window)")
            warnings += 1

    missing = [fn for fn, p in (("log.md", log_p), ("memory.md", mem_p), ("context.md", ctx_p)) if not p.is_file()]
    if not missing:
        print(f"  C2 silo triplet      {PASS}")
    else:
        missing_str = ", ".join(missing)
        print(f"  C2 silo triplet      {FAIL} missing: {missing_str}")
        violations += 1

    if log_p.is_file():
        ltxt = log_p.read_text(encoding="utf-8", errors="replace")
        if not ltxt.strip():
            print(f"  C4 log.md shape      {WARN} log.md is empty")
            warnings += 1
        elif DATE_LINE_RE.search(ltxt) or len(ltxt.splitlines()) <= 6:
            print(f"  C4 log.md shape      {PASS}")
        else:
            print(f"  C4 log.md shape      {FAIL} no dated entry found")
            violations += 1

    if not mem_p.is_file():
        print(f"  C5 memory.md         {FAIL} memory.md missing")
        violations += 1
    else:
        mtxt = mem_p.read_text(encoding="utf-8", errors="replace")
        bullets = len(BULLET_RE.findall(mtxt))
        if bullets == 0:
            print(f"  C5 memory.md         {WARN} only starter template")
            warnings += 1
        else:
            print(f"  C5 memory.md         {PASS} {bullets} bullet(s)")

    bad = malformed_by_agent.get(aid, 0)
    if bad == 0 and global_orphans == 0:
        print(f"  C6 learnings         {PASS}")
    elif bad > 0:
        print(f"  C6 learnings         {FAIL} {bad} malformed learning(s) for {aid}")
        violations += 1
    else:
        print(f"  C6 learnings         {WARN} {global_orphans} global orphan(s) in learnings/raw/")
        warnings += 1

print()
if violations == 0 and warnings == 0:
    print(f"{BOLD}Summary:{RESET} {len(silos)} agent(s) checked · clean")
else:
    print(f"{BOLD}Summary:{RESET} {len(silos)} agent(s) checked · {violations} violation(s) · {warnings} warning(s)")
sys.exit(1 if violations > 0 else 0)
PY_COMP
