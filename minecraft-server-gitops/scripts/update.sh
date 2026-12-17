#!/usr/bin/env bash
# Install (or change) the server jar. Restarts the service if it is running,
# unless MC_RESTART=false.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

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
target="$MC_ROOT/jars/${MC_TYPE}-${resolved}.jar"

if [ -s "$target" ]; then
  log "Jar already present: $target"
else
  log "Downloading $MC_TYPE $resolved"
  tmp="$(mktemp "$MC_ROOT/jars/.download.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  curl -fsSL --connect-timeout 15 --max-time 300 -o "$tmp" "$url"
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
  mv "$tmp" "$target"
  trap - EXIT
fi

chown "$MC_USER:$MC_USER" "$target"
ln -sfn "$target" "$MC_ROOT/server.jar"
chown -h "$MC_USER:$MC_USER" "$MC_ROOT/server.jar"
log "Active jar: $MC_TYPE $resolved"

# Keep the unit's copy of the settings (incl. JVM flags) in step with the repo.
if [ -f "$MC_ROOT/server.env" ]; then
  write_server_env "$resolved"
fi

if [ "$MC_RESTART" = true ] && service_active; then
  log "Restarting $MC_SERVICE"
  systemctl restart "$MC_SERVICE"
fi
