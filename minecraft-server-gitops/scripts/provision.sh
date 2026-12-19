#!/usr/bin/env bash
# Idempotent full provision: packages, service user, layout, jar, systemd unit.
# Safe to re-run at any time; it never touches an existing world.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

# Overrides come in as KEY=VALUE arguments: sudo will not pass env vars through.
for arg in "$@"; do
  case "$arg" in
    MC_TYPE=|MC_VERSION=|MC_MEMORY=) ;;
    MC_TYPE=*|MC_VERSION=*|MC_MEMORY=*) export "${arg?}" ;;
    *) die "unknown argument: $arg (expected MC_TYPE=, MC_VERSION= or MC_MEMORY=)" ;;
  esac
done

load_env "$REPO_DIR/config/server.env"

: "${MC_ACCEPT_EULA:=true}"
# Defaults so a trimmed-down server.env fails with a real message instead of
# "unbound variable" from set -u.
: "${MC_TYPE:=paper}"
: "${MC_VERSION:=latest}"
: "${MC_MEMORY:=4G}"
: "${MC_JAVA_ARGS:=}"
: "${MC_JAVA_VERSION:=21}"

[ "$(id -u)" -eq 0 ] || die "provision.sh must run as root (use sudo)"
[ "$MC_ACCEPT_EULA" = true ] || die "set MC_ACCEPT_EULA=true to accept the Minecraft EULA"

log "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl jq tar "openjdk-${MC_JAVA_VERSION}-jre-headless"

if ! id -u "$MC_USER" >/dev/null 2>&1; then
  log "Creating service user $MC_USER"
  useradd --system --create-home --home-dir "$MC_ROOT" --shell /usr/sbin/nologin "$MC_USER"
fi

log "Preparing $MC_ROOT"
# $MC_ROOT sits in a root-owned parent, so root may create it; its contents are the service user's.
install -d -o "$MC_USER" -g "$MC_USER" -m 750 "$MC_ROOT"
as_mc mkdir -p -m 750 "$MC_ROOT/bin" "$MC_ROOT/jars" "$MC_ROOT/backups"

log "Accepting EULA"
printf 'eula=true\n' | as_mc tee "$MC_ROOT/eula.txt" >/dev/null

log "Installing runtime scripts"
as_mc tee "$MC_ROOT/bin/run.sh" <"$REPO_DIR/scripts/runtime/run.sh" >/dev/null
as_mc chmod 750 "$MC_ROOT/bin/run.sh"

log "Writing $MC_ROOT/server.env"
write_server_env "$MC_VERSION"

log "Installing systemd unit"
_sed_root="${MC_ROOT//\\/\\\\}"; _sed_root="${_sed_root//&/\\&}"; _sed_root="${_sed_root//|/\\|}"
_sed_user="${MC_USER//\\/\\\\}"; _sed_user="${_sed_user//&/\\&}"; _sed_user="${_sed_user//|/\\|}"
sed -e "s|__MC_ROOT__|$_sed_root|g" -e "s|__MC_USER__|$_sed_user|g" \
  "$REPO_DIR/scripts/runtime/minecraft.service" > "/etc/systemd/system/${MC_SERVICE}.service"
systemctl daemon-reload
systemctl enable "$MC_SERVICE"

log "Installing server jar"
MC_RESTART=false "$REPO_DIR/scripts/update.sh"

log "Syncing config"
MC_RESTART=false "$REPO_DIR/scripts/sync-config.sh"

log "Starting $MC_SERVICE"
systemctl restart "$MC_SERVICE"
sleep 5
systemctl --no-pager --lines=20 status "$MC_SERVICE"
