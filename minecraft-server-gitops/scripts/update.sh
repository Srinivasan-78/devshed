#!/usr/bin/env bash
# Install (or change) the server jar. Restarts the service if it is running,
# unless MC_RESTART=false or --no-restart (sudo cannot pass env vars).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

[ "${1:-}" = --no-restart ] && MC_RESTART=false
load_env "$REPO_DIR/config/server.env"
: "${MC_RESTART:=true}"
# Same defaults as provision.sh, whose own are not exported to this script.
: "${MC_TYPE:=paper}"
: "${MC_VERSION:=latest}"
: "${MC_MEMORY:=4G}"
: "${MC_JAVA_ARGS:=}"

need curl; need jq

# Assign first: `read ... <<<"$(...)"` reports read's status, so a failure inside
# resolve_jar_url would be swallowed and we would carry on with empty values.
jar_info="$(resolve_jar_url "$MC_TYPE" "$MC_VERSION")"
read -r resolved url algo checksum <<<"$jar_info"
[ -n "$resolved" ] && [ -n "$url" ] && [ -n "$algo" ] && [ -n "$checksum" ] \
  || die "could not resolve $MC_TYPE $MC_VERSION"
# The version comes from config/ and ends up in a path written as root.
case "$resolved" in *[!A-Za-z0-9._-]*|*..*) die "invalid version: $resolved" ;; esac
target="$MC_ROOT/jars/${MC_TYPE}-${resolved}.jar"

if [ -s "$target" ]; then
  log "Jar already present: $target"
else
  log "Downloading $MC_TYPE $resolved"
  tmp="$(as_mc mktemp "$MC_ROOT/jars/.download.XXXXXX")"
  trap 'as_mc rm -f "$tmp"' EXIT
  as_mc curl -fsSL --connect-timeout 15 --max-time 300 -o "$tmp" "$url"
  [ -s "$tmp" ] || die "downloaded jar is empty"
  case "$algo" in
    sha1)
      need sha1sum
      printf '%s  %s\n' "$checksum" "$tmp" | sha1sum -c - >/dev/null \
        || die "checksum mismatch for downloaded $MC_TYPE $resolved"
      ;;
    sha256)
      need sha256sum
      printf '%s  %s\n' "$checksum" "$tmp" | sha256sum -c - >/dev/null \
        || die "checksum mismatch for downloaded $MC_TYPE $resolved"
      ;;
    *)
      die "unsupported checksum algorithm: $algo"
      ;;
  esac
  as_mc mv -f "$tmp" "$target"
  trap - EXIT
fi

# From here on the live install changes; put the old jar and server.env back if
# any later step fails, so the unit never points at a half-applied update.
prev_jar="$(readlink "$MC_ROOT/server.jar" 2>/dev/null || true)"
prev_env=""
[ -f "$MC_ROOT/server.env" ] && prev_env="$(as_mc cat "$MC_ROOT/server.env")"
restore_previous() {
  log "Update failed; restoring the previous jar and server.env"
  if [ -n "$prev_jar" ]; then
    as_mc ln -sfn "$prev_jar" "$MC_ROOT/server.jar"
  fi
  if [ -n "$prev_env" ]; then
    printf '%s\n' "$prev_env" | as_mc tee "$MC_ROOT/server.env" >/dev/null
  fi
  if [ "$MC_RESTART" = true ]; then
    systemctl restart "$MC_SERVICE" || true
  fi
}
trap '[ "$?" -eq 0 ] || restore_previous' EXIT

as_mc ln -sfn "$target" "$MC_ROOT/server.jar"
log "Active jar: $MC_TYPE $resolved"

# Keep the unit's copy of the settings (incl. JVM flags) in step with the repo.
if [ -f "$MC_ROOT/server.env" ]; then
  write_server_env "$resolved"
fi

if [ "$MC_RESTART" = true ] && service_active; then
  log "Restarting $MC_SERVICE"
  systemctl restart "$MC_SERVICE"
fi
trap - EXIT
