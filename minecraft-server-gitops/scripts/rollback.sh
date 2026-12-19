#!/usr/bin/env bash
# Snapshot the active jar, server.env and synced config before a deploy, and
# put them back (and restart) if the deploy fails.
# Usage: rollback.sh snapshot|restore
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

# Root-owned, outside MC_ROOT, so the service user cannot tamper with it.
snap="${MC_STATE_DIR:-/var/lib/mc-deploy}/last-good"
FILES=(server.env server.properties ops.json whitelist.json banned-players.json)

case "${1:-}" in
  snapshot)
    rm -rf "$snap"
    install -d -m 700 "$snap"
    if [ -L "$MC_ROOT/server.jar" ]; then
      readlink "$MC_ROOT/server.jar" > "$snap/server.jar.target"
    fi
    for f in "${FILES[@]}"; do
      # Read as the service user: MC_ROOT is theirs, so they could plant a symlink.
      if [ -f "$MC_ROOT/$f" ]; then
        # shellcheck disable=SC2024 # the redirect is meant to run as root
        sudo -u "$MC_USER" cat -- "$MC_ROOT/$f" > "$snap/$f"
      fi
    done
    log "Saved the current build to $snap"
    ;;
  restore)
    [ -d "$snap" ] || die "no snapshot at $snap; nothing to roll back to"
    if [ -f "$snap/server.jar.target" ]; then
      target="$(cat "$snap/server.jar.target")"
      case "$target" in
        "$MC_ROOT/jars/"*.jar) ;;
        *) die "refusing to restore unexpected jar target: $target" ;;
      esac
      [ -s "$target" ] || die "previous jar is gone: $target"
      as_mc ln -sfn "$target" "$MC_ROOT/server.jar"
    fi
    for f in "${FILES[@]}"; do
      if [ -f "$snap/$f" ]; then
        as_mc tee "$MC_ROOT/$f" <"$snap/$f" >/dev/null
        as_mc chmod 640 "$MC_ROOT/$f"
      fi
    done
    log "Restarting $MC_SERVICE on the previous build"
    systemctl restart "$MC_SERVICE"
    ;;
  *)
    die "usage: rollback.sh snapshot|restore"
    ;;
esac
