#!/usr/bin/env bash
# Wait until the server has really finished starting: the unit is active, this
# run of it has logged "Done (", and the game port is listening. On timeout,
# print the journal tail and fail. Usage: wait-ready.sh [timeout-seconds]
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

timeout="${1:-120}"
case "$timeout" in ''|*[!0-9]*) die "timeout must be a number of seconds: $timeout" ;; esac

port="$(grep -m1 '^server-port=' <<<"$(as_mc cat "$MC_ROOT/server.properties" 2>/dev/null)" | cut -d= -f2 | tr -d '\r' || true)"
case "$port" in ''|*[!0-9]*) port=25565 ;; esac

deadline=$((SECONDS + timeout))
while :; do
  if service_active; then
    # The invocation ID scopes the log to the current run, so a "Done (" from
    # before the restart cannot count.
    run_id="$(systemctl show -p InvocationID --value "$MC_SERVICE")"
    if [ -n "$run_id" ] \
      && journalctl --no-pager -q -o cat "_SYSTEMD_INVOCATION_ID=$run_id" | grep -F 'Done (' >/dev/null \
      && [ -n "$(ss -Hltn "sport = :$port")" ]; then
      log "$MC_SERVICE is ready (port $port listening)"
      exit 0
    fi
  fi
  [ "$SECONDS" -lt "$deadline" ] || break
  sleep 3
done

printf 'error: %s not ready within %ss; last log lines:\n' "$MC_SERVICE" "$timeout" >&2
journalctl -u "$MC_SERVICE" -n 40 --no-pager >&2 || true
exit 1
