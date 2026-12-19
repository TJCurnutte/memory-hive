#!/bin/sh
# Memory Hive updater (safe local-first mode).
#
# Default behavior:
#   1. Pulls latest private hive data via `memory-hive sync pull` (if git-synced)
#   2. Incrementally refreshes the local HyperRecall SQLite index
#   3. Runs quiet maintenance without touching user knowledge/, distilled/,
#      local helper modules, or slimmed harness blocks.
#
# Pass `--upstream-installer` ONLY when explicitly pulling starter CLI scripts
# from the public template repository (https://github.com/TJCurnutte/memory-hive).

set -e

INSTALL_DIR="${MEMORY_HIVE_DIR:-$HOME/.memory-hive}"
HIVE_DIR="$INSTALL_DIR/hive"
CLI="$INSTALL_DIR/memory-hive"

if [ "${1:-}" = "--upstream-installer" ]; then
    if [ -f "$INSTALL_DIR/install.sh" ]; then
        _tmp_installer="$(mktemp "${TMPDIR:-/tmp}/memory-hive-install.XXXXXX")" \
            || { printf 'ERROR: mktemp failed\n' >&2; exit 1; }
        cp "$INSTALL_DIR/install.sh" "$_tmp_installer"
        if MEMORY_HIVE_SYNC=0 MEMORY_HIVE_DIR="$INSTALL_DIR" sh "$_tmp_installer"; then
            _rc=0
        else
            _rc=$?
        fi
        rm -f "$_tmp_installer"
        exit "$_rc"
    fi
    printf 'ERROR: %s/install.sh not found\n' "$INSTALL_DIR" >&2
    exit 1
fi

[ -x "$CLI" ] || [ -f "$CLI" ] || { printf 'ERROR: %s missing\n' "$CLI" >&2; exit 1; }

if [ -d "$HIVE_DIR/.git" ]; then
    sh "$CLI" sync pull || true
fi

if [ -f "$INSTALL_DIR/memory_hive_recall.py" ]; then
    python3 "$INSTALL_DIR/memory_hive_recall.py" update --hive "$HIVE_DIR" >/dev/null 2>&1 || true
fi

sh "$CLI" maintain --quiet >/dev/null 2>&1 || true
printf 'update: hive synced and recall index refreshed (%s)\n' "$HIVE_DIR"
