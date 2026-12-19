#!/bin/sh
# shellcheck disable=SC2269
# Memory Hive Claude Code Stop hook (installed by install.sh, paths rendered).
# Thin wrapper: the policy lives once in hooks/stop_common.py, which nudges a
# session at most once when it did substantive work but logged nothing.
#
# Contract: NEVER trap a session. Any failure path exits 0 with no output.
# Runtime kill switch: MEMORY_HIVE_HOOKS_DISABLE=1.

[ "${MEMORY_HIVE_HOOKS_DISABLE:-0}" = "1" ] && exit 0
command -v python3 >/dev/null 2>&1 || exit 0

INSTALL_DIR="${INSTALL_DIR}"
exec python3 "$INSTALL_DIR/hooks/stop_common.py" claude 2>/dev/null || exit 0
