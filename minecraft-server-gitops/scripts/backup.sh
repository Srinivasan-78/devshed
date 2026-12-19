#!/usr/bin/env bash
# Consistent world backup: pause saves, flush to disk, tar, resume.
# --pre-deploy writes predeploy-*.tar.gz with its own retention, so deploys
# never prune the scheduled world-*.tar.gz backups.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

: "${MC_BACKUP_DIR:=$MC_ROOT/backups}"
: "${MC_BACKUP_KEEP:=7}"
: "${MC_PREDEPLOY_KEEP:=3}"
: "${MC_SAVE_TIMEOUT:=60}"

prefix=world keep="$MC_BACKUP_KEEP"
if [ "${1:-}" = --pre-deploy ]; then
  prefix=predeploy keep="$MC_PREDEPLOY_KEEP"
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
archive="$MC_BACKUP_DIR/$prefix-$stamp.tar.gz"
as_mc mkdir -p -m 750 "$MC_BACKUP_DIR"

# The dimension folders are named after level-name, which is configurable.
level="$(grep -m1 '^level-name=' <<<"$(as_mc cat "$MC_ROOT/server.properties" 2>/dev/null)" | cut -d= -f2- | tr -d '\r' || true)"
level="${level:-world}"
case "$level" in
  -*|.|..|*/*|*..*) die "invalid level-name '$level' in $MC_ROOT/server.properties" ;;
esac

worlds=()
for d in "$level" "${level}_nether" "${level}_the_end"; do
  [ -d "$MC_ROOT/$d" ] && worlds+=("$d")
done

# A freshly provisioned server has no world until it has booted once. tar would
# refuse to build an empty archive and fail the deploy, so stop here instead.
if [ ${#worlds[@]} -eq 0 ]; then
  log "No world data under $MC_ROOT yet; nothing to back up"
  exit 0
fi

running=false
tmp_archive=""

# Always resume saves and remove any partial temp archive on exit. Installed
# before save-off so an error in between can never leave saves disabled.
resume() {
  if [ "$running" = true ]; then
    running=false
    log "Resuming world saves"
    (mc_console "save-on") || log "warning: could not resume saves"
  fi
}
cleanup() {
  resume
  [ -n "$tmp_archive" ] && as_mc rm -f "$tmp_archive"
}
trap cleanup EXIT

if service_active; then
  running=true
  log "Pausing world saves"
  mc_console "save-off"
  # Only a "Saved the game" logged after this point counts.
  server_log="$MC_ROOT/logs/latest.log"
  log_offset="$(stat -c %s "$server_log" 2>/dev/null || echo 0)"
  mc_console "save-all flush"
  waited=0
  until tail -c "+$((log_offset + 1))" "$server_log" 2>/dev/null | grep -F 'Saved the game' >/dev/null; do
    [ "$waited" -lt "$MC_SAVE_TIMEOUT" ] \
      || die "server did not confirm 'Saved the game' within ${MC_SAVE_TIMEOUT}s; not archiving a half-written world"
    sleep 1
    waited=$((waited + 1))
  done
fi

tmp_archive="$(as_mc mktemp "$MC_BACKUP_DIR/.$prefix-$stamp.tar.gz.XXXXXX")"
tar_excludes=(--exclude='*/logs' --exclude='*/crash-reports' --exclude='logs' --exclude='crash-reports')
if command -v pigz >/dev/null 2>&1; then
  log "Archiving world data to $archive (parallel pigz compression)"
  as_mc tar "${tar_excludes[@]}" -I pigz -cf "$tmp_archive" -C "$MC_ROOT" -- "${worlds[@]}"
else
  log "Archiving world data to $archive (gzip compression)"
  as_mc tar "${tar_excludes[@]}" -czf "$tmp_archive" -C "$MC_ROOT" -- "${worlds[@]}"
fi
log "Verifying archive integrity"
as_mc tar -tzf "$tmp_archive" >/dev/null
as_mc mv -f "$tmp_archive" "$archive"
tmp_archive=""

resume
trap - EXIT

# Non-fatal: the backup itself already succeeded, and failing here would stop
# the workflow from ever seeing the ARCHIVE= line below.
log "Pruning to the newest $keep $prefix backups"
{ find "$MC_BACKUP_DIR" -maxdepth 1 -type f -name "$prefix-*.tar.gz" -printf '%T@ %p\0' \
    | sort -z -rn \
    | tail -z -n "+$((keep + 1))" \
    | sed -z 's/^[^ ]* //' \
    | as_mc xargs -0 -r rm -f; } || log "warning: could not prune old backups"

log "Backup complete: $archive ($(du -h "$archive" | cut -f1))"
# Parsed by the backup workflow over SSH.
printf 'ARCHIVE=%s\n' "$archive"
