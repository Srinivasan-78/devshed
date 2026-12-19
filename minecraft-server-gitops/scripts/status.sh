#!/usr/bin/env bash
# Short health report, printed at the end of every workflow.
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

{
  # is-active prints the state *and* exits non-zero when it is not running, so
  # `|| echo unknown` would emit two lines and break the table.
  state="$(systemctl is-active "$MC_SERVICE" 2>/dev/null || true)"
  # Read as the service user: root would follow a planted symlink to a root-only file.
  props="$(as_mc cat "$MC_ROOT/server.properties" 2>/dev/null || true)"
  port="$(grep -m1 '^server-port=' <<<"$props" | cut -d= -f2 | tr -d '\r' || true)"
  level="$(grep -m1 '^level-name=' <<<"$props" | cut -d= -f2- | tr -d '\r' || true)"
  level="${level:-world}"
  # Same rules as backup.sh: never hand an option-like or path-escaping name to du.
  case "$level" in -*|.|..|*/*|*..*) level="" ;; esac

  printf '### Minecraft server\n\n'
  printf '| Field | Value |\n|---|---|\n'
  printf '| Unit | `%s` |\n' "$MC_SERVICE"
  printf '| State | %s |\n' "${state:-unknown}"
  if [ -f "$MC_ROOT/server.env" ]; then
    env_text="$(as_mc cat "$MC_ROOT/server.env" 2>/dev/null || true)"
    mc_type="$(grep -m1 '^MC_TYPE=' <<<"$env_text" | cut -d= -f2 || true)"
    mc_version="$(grep -m1 '^MC_VERSION=' <<<"$env_text" | cut -d= -f2 || true)"
    printf '| Build | %s %s |\n' \
      "${mc_type:-unknown}" \
      "${mc_version:-unknown}"
  fi
  printf '| Port | %s |\n' "${port:-n/a}"
  printf '| World size | %s |\n' "$({ [ -n "$level" ] && du -sh -- "$MC_ROOT/$level" 2>/dev/null; } | cut -f1 | grep . || echo n/a)"
}

# Fenced: this is appended to $GITHUB_STEP_SUMMARY, where unfenced log lines
# would be reflowed into one unreadable paragraph.
echo
echo "Recent log:"
echo '```'
journalctl -u "$MC_SERVICE" -n 15 --no-pager 2>/dev/null || true
echo '```'
