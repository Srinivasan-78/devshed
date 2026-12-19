#!/usr/bin/env bash
# Install the deploy scripts root-owned under /usr/local/lib/mc-deploy, where
# the deploy user (who may sudo them) cannot edit them. config/ stays where the
# workflows rsync it; the install only links to it. Run by hand as root, after
# reviewing the scripts, on first setup and after every change to scripts/.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib.sh
source "$REPO_DIR/scripts/lib.sh"

DEST=/usr/local/lib/mc-deploy

[ "$(id -u)" -eq 0 ] || die "install.sh must run as root (use sudo)"
[ "$REPO_DIR" != "$DEST" ] || die "run install.sh from the synced copy, not from $DEST"

install -d -o root -g root -m 755 "$DEST" "$DEST/scripts" "$DEST/scripts/runtime"
install -o root -g root -m 755 "$REPO_DIR"/scripts/*.sh "$DEST/scripts/"
install -o root -g root -m 644 "$REPO_DIR"/scripts/runtime/minecraft.service "$DEST/scripts/runtime/"
install -o root -g root -m 755 "$REPO_DIR"/scripts/runtime/run.sh "$DEST/scripts/runtime/"
ln -sfn "$REPO_DIR/config" "$DEST/config"
log "Installed scripts to $DEST/scripts (config -> $REPO_DIR/config)"
