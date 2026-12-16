#!/bin/sh
# Stage the served site into one folder. Used by GitHub Pages (pages.yml: `_site`)
# and Cloudflare Pages (deploy-cloudflare.yml: `dist/devshed`, so the path is the
# same on devshed.pages.dev and on srinidevops.com/devshed/).
set -eu
out="${1:?usage: build-site.sh <out-dir>}"
mkdir -p "$out/shared" "$out/panels" "$out/browser-pdf-tools" "$out/doc2md-action/site" \
  "$out/self-healing-deployment/dashboard" "$out/self-healing-deployment/deployment_log" \
  "$out/minecraft-server-gitops/config"
touch "$out/.nojekyll"
cp index.html "$out/"
cp -r shared/* "$out/shared/"
cp -r panels/* "$out/panels/"
cp browser-pdf-tools/index.html browser-pdf-tools/app.js browser-pdf-tools/style.css "$out/browser-pdf-tools/"
cp -r doc2md-action/site/* "$out/doc2md-action/site/"
cp -r self-healing-deployment/dashboard/* "$out/self-healing-deployment/dashboard/"
cp -r self-healing-deployment/deployment_log/* "$out/self-healing-deployment/deployment_log/"
cp -r minecraft-server-gitops/config/* "$out/minecraft-server-gitops/config/"
