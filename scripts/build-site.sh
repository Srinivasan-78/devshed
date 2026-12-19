#!/bin/sh
# Stage the served site into one folder for Cloudflare Pages: `dist/devshed`, so the
# path is the same on devshed.pages.dev and on srinidevops.com/devshed/.
set -eu
out="${1:?usage: build-site.sh <out-dir>}"
case "$out" in
  /*) ;;
  *) out="$(pwd)/$out" ;;
esac
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_DIR"
rm -rf "$out"
mkdir -p "$out/shared" "$out/panels" "$out/browser-pdf-tools" "$out/doc2md-action/site" \
  "$out/self-healing-deployment/dashboard" "$out/self-healing-deployment/deployment_log" \
  "$out/minecraft-server-gitops/config"
cp index.html "$out/"
cp -R shared/. "$out/shared/"
cp -R panels/. "$out/panels/"
cp browser-pdf-tools/index.html browser-pdf-tools/app.js browser-pdf-tools/style.css "$out/browser-pdf-tools/"
cp -R doc2md-action/site/. "$out/doc2md-action/site/"
cp -R self-healing-deployment/dashboard/. "$out/self-healing-deployment/dashboard/"
cp -R self-healing-deployment/deployment_log/. "$out/self-healing-deployment/deployment_log/"
cp -R minecraft-server-gitops/config/. "$out/minecraft-server-gitops/config/"
