#!/usr/bin/env bash
# Push config/ from the repo to the server. The repo is the source of truth for
# these files; anything edited in-game (ops, whitelist) is overwritten.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

[ "${1:-}" = --no-restart ] && MC_RESTART=false
: "${MC_RESTART:=true}"

FILES=(server.properties ops.json whitelist.json banned-players.json)
changed=false

# Stage config/ through read_config so every later check and install works on
# a root-owned copy, never on a path the deploy user can swap underneath us.
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
for f in "${FILES[@]}"; do
  [ -f "$REPO_DIR/config/$f" ] || continue
  read_config "$REPO_DIR/config/$f" > "$stage/$f" || die "cannot read config/$f"
done

# The committed samples ship a placeholder UUID. Pushing it would whitelist
# nobody and op nobody, so refuse until it is replaced with real values.
need jq
for f in ops.json whitelist.json banned-players.json; do
  src="$stage/$f"
  [ -f "$src" ] || continue
  jq -e . "$src" >/dev/null || die "$f is not valid JSON"
  jq -e 'type == "array"' "$src" >/dev/null || die "$f must be a JSON array"
  if jq -e 'any(.[]; .uuid == "00000000-0000-0000-0000-000000000000")' "$src" >/dev/null; then
    die "$f still contains the placeholder UUID; replace it with real player UUIDs or use an empty list []"
  fi
done

for f in "${FILES[@]}"; do
  src="$stage/$f"
  [ -f "$src" ] || continue
  if ! cmp -s "$src" "$MC_ROOT/$f"; then
    log "Updating $f"
    as_mc tee "$MC_ROOT/$f" <"$src" >/dev/null
    as_mc chmod 640 "$MC_ROOT/$f"
    changed=true
  fi
done

if [ "$changed" = false ]; then
  log "Config already up to date"
  exit 0
fi

if [ "$MC_RESTART" = true ] && service_active; then
  # A restart applies every file at once, server.properties included.
  log "Restarting $MC_SERVICE to apply the new config"
  systemctl restart "$MC_SERVICE"
fi
