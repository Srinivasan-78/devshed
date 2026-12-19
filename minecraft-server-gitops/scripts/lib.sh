#!/usr/bin/env bash
# Shared helpers. Sourced by the other scripts; not executed directly.

MC_ROOT="${MC_ROOT:-/opt/minecraft}"
MC_USER="${MC_USER:-minecraft}"
MC_SERVICE="${MC_SERVICE:-minecraft}"

log() { printf '==> %s\n' "$*"; }
# Run a command as the service user. Everything under $MC_ROOT is writable by that user,
# so root must never create, write or chown there: a planted symlink would redirect it.
as_mc() { runuser -u "$MC_USER" -- "$@"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

need() {
  command -v "$1" >/dev/null 2>&1 || die "required command not found: $1"
}

# Read a config file with the privileges of the user who ran sudo. config/ is
# writable by the deploy user, so reading it as root would let them point a file
# at something only root can read.
read_config() {
  if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
    sudo -u "$SUDO_USER" cat -- "$1"
  else
    cat -- "$1"
  fi
}

# Load the repo's server definition, letting already-exported values win so
# workflow inputs can override the committed defaults. Only MC_* keys are
# accepted: anything else (PATH, LD_PRELOAD, ...) would reach root's commands.
load_env() {
  local file="${1:?env file required}"
  [ -f "$file" ] || die "missing env file: $file"
  local content line key value
  content="$(read_config "$file")" || die "cannot read env file: $file"
  # `|| [ -n "$line" ]` so a final line without a trailing newline is not lost.
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    case "$line" in ''|\#*) continue ;; esac
    case "$line" in *=*) ;; *) continue ;; esac
    key="${line%%=*}"
    case "$key" in MC_*) ;; *) continue ;; esac
    case "$key" in *[!A-Za-z0-9_]*) continue ;; esac
    value="${line#*=}"
    # Strip one layer of matching surrounding quotes.
    case "$value" in
      \"*\") value="${value#\"}"; value="${value%\"}" ;;
      \'*\') value="${value#\'}"; value="${value%\'}" ;;
    esac
    if [ -z "${!key:-}" ]; then
      export "$key=$value"
    fi
  done <<<"$content"
}

# write_server_env <version>: (re)write server.env, which run.sh sources as the service user.
# Not a systemd EnvironmentFile: PID 1 would read it as root and follow a planted symlink.
write_server_env() {
  as_mc tee "$MC_ROOT/server.env" >/dev/null <<EOF
MC_TYPE=$(printf %q "$MC_TYPE")
MC_VERSION=$(printf %q "$1")
MC_MEMORY=$(printf %q "$MC_MEMORY")
MC_JAVA_ARGS=$(printf %q "${MC_JAVA_ARGS:-}")
EOF
}

# resolve_jar_url <vanilla|paper> <version|latest>
# Prints "<resolved_version> <url> <checksum_algo> <checksum>".
resolve_jar_url() {
  local type="$1" version="$2" url resolved algo checksum

  case "$type" in
    vanilla)
      local manifest meta_url version_json
      manifest="$(curl -fsSL --connect-timeout 15 --max-time 30 https://launchermeta.mojang.com/mc/game/version_manifest_v2.json)" \
        || die "could not fetch Mojang version manifest"
      if [ "$version" = latest ]; then
        resolved="$(printf '%s' "$manifest" | jq -r '.latest.release')"
      else
        resolved="$version"
      fi
      meta_url="$(printf '%s' "$manifest" | jq -r --arg v "$resolved" \
        '.versions[] | select(.id == $v) | .url')"
      [ -n "$meta_url" ] && [ "$meta_url" != null ] \
        || die "unknown Minecraft version: $resolved"
      version_json="$(curl -fsSL --connect-timeout 15 --max-time 30 "$meta_url")" \
        || die "could not fetch version metadata for $resolved"
      url="$(printf '%s' "$version_json" | jq -r '.downloads.server.url // empty')"
      checksum="$(printf '%s' "$version_json" | jq -r '.downloads.server.sha1 // empty')"
      algo="sha1"
      ;;
    paper)
      local candidates
      if [ "$version" = latest ]; then
        # .versions is {"1.21": ["1.21.11", "1.21.11-rc3", ...], ...}, newest
        # first; skip pre-releases and release candidates.
        candidates="$(curl -fsSL --connect-timeout 15 --max-time 30 https://fill.papermc.io/v3/projects/paper \
          | jq -r '.versions[][] | select(test("-") | not)')" \
          || die "could not fetch Paper version list"
      else
        candidates="$version"
      fi
      # Builds come newest first. A brand-new version can have only ALPHA/BETA
      # builds, so `latest` walks back to the newest version with a STABLE one.
      url=""
      checksum=""
      algo="sha256"
      for resolved in $candidates; do
        local build_json
        if ! build_json="$(curl -fsSL --connect-timeout 15 --max-time 30 "https://fill.papermc.io/v3/projects/paper/versions/${resolved}/builds?channel=STABLE")"; then
          url=""
          continue
        fi
        url="$(printf '%s' "$build_json" | jq -r 'first | .downloads["server:default"].url // empty')" || { url=""; continue; }
        checksum="$(printf '%s' "$build_json" | jq -r 'first | .downloads["server:default"].checksums.sha256 // empty')" || { url=""; checksum=""; continue; }
        [ -n "$url" ] && [ -n "$checksum" ] && break
      done
      ;;
    *)
      die "unsupported server type: $type (expected vanilla or paper)"
      ;;
  esac

  [ -n "$url" ] && [ "$url" != null ] || die "could not resolve a jar URL for $type $version"
  [ -n "$checksum" ] && [ "$checksum" != null ] || die "could not resolve a checksum for $type $version"
  printf '%s %s %s %s\n' "$resolved" "$url" "$algo" "$checksum"
}

# service_active -> 0 when the unit is running
service_active() {
  systemctl is-active --quiet "$MC_SERVICE"
}

# Send a console command to the running server through its stdin FIFO.
# Opening a FIFO for writing blocks until something is reading it, so a server
# that died without tearing down the FIFO would hang the caller forever. Cap it.
mc_console() {
  [ -p "$MC_ROOT/console.in" ] || die "console FIFO missing; is the server installed?"
  printf '%s\n' "$*" \
    | timeout -k 2 10 sudo -u "$MC_USER" tee "$MC_ROOT/console.in" >/dev/null \
    || die "timed out sending console command: $*"
}
