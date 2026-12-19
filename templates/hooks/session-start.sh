#!/bin/sh
# shellcheck disable=SC2269,SC2016  # ${HIVE_DIR}/${INSTALL_DIR} self-assigns are
# template placeholders rendered by install.sh; backticks in printf are
# literal markdown.
# Memory Hive SessionStart hook (installed by install.sh, paths rendered).
# Injects a compact hydration note into new sessions as additionalContext:
# who the operator is, the active silo id, and how to pull task-specific memory
# on demand instead of reading whole journals.
#
# Contract: NEVER break a session. Any failure path exits 0 with no output.
# Runtime kill switch: MEMORY_HIVE_HOOKS_DISABLE=1.

[ "${MEMORY_HIVE_HOOKS_DISABLE:-0}" = "1" ] && exit 0

HIVE_DIR="${HIVE_DIR}"
INSTALL_DIR="${INSTALL_DIR}"
AGENT="${MEMORY_HIVE_AGENT_ID:-main}"

[ -d "$HIVE_DIR" ] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0

_payload="$(cat 2>/dev/null || :)"

CTX_FILE="$(mktemp 2>/dev/null)" || exit 0
trap 'rm -f "$CTX_FILE"' EXIT INT TERM

{
    printf 'Memory Hive hydration for agent `%s` (hive: %s).\n\n' "$AGENT" "$HIVE_DIR"
    if [ -f "$HIVE_DIR/knowledge/HUMAN_CONTEXT.md" ]; then
        sed -n '1,30p' "$HIVE_DIR/knowledge/HUMAN_CONTEXT.md" 2>/dev/null
        printf '\n'
    fi
    printf 'Do not read whole `log.md` or `index.md` files on boot. Pull what the task needs:\n'
    printf -- '- MCP `ask_hive` (max_tokens 1200, for_agent "%s"), or\n' "$AGENT"
    printf -- '- `sh %s/memory-hive recall bundle "<task>" --for %s --max-tokens 1200 --cache`\n' "$INSTALL_DIR" "$AGENT"
    printf 'Full operating contract on demand: `memory-hive guide` (or `guide write|retrieve|lanes`).\n'
    printf 'Log one line after substantive work: `memory-hive log --agent %s "<outcome>"`.\n' "$AGENT"
} > "$CTX_FILE" 2>/dev/null

MH_AGENT="$AGENT" MH_HIVE="$HIVE_DIR" MH_PAYLOAD="$_payload" \
    python3 - "$CTX_FILE" <<'PY'
import json, os, sys

try:
    body = open(sys.argv[1], encoding="utf-8", errors="replace").read()
except Exception:
    sys.exit(0)
if not body.strip():
    sys.exit(0)

model = ""
try:
    payload = json.loads(os.environ.get("MH_PAYLOAD") or "{}")
    if isinstance(payload, dict):
        model = str(payload.get("model") or "").strip()
except Exception:
    pass

header = "Memory Hive hydration (agent: %s, hive: %s%s)\n\n" % (
    os.environ.get("MH_AGENT", "main"),
    os.environ.get("MH_HIVE", ""),
    (", model: " + model) if model else "",
)
print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": header + body,
    }
}))
PY
exit 0
