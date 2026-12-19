<p align="center"><img src="https://raw.githubusercontent.com/Srinivasan-78/devshed/main/.github/banner.png" alt="DevShed. Seven tools: PDF tools, docs to Markdown, self-healing deploys, free cloud servers, study videos, Minecraft GitOps, and CI cost optimizer." width="100%" /></p>

# DevShed

Unified 7-in-1 developer & SRE utility suite (Python, Rust, TypeScript/JS, Terraform, Ansible), deployed on Cloudflare Pages:

1. **Browser PDF Tools** (`browser-pdf-tools/`) — Merge, split, rotate, watermark, redact, and rearrange PDFs client-side, with optional PyMuPDF text editing and Doc2MD handoff.
2. **Doc2MD** (`doc2md-action/`) — Convert documents to Markdown and token-budgeted `llms.txt` / `llms-full.txt` bundles in the browser, via GitHub Action, or with the Rust CLI (`doc2md-rs`).
3. **Self-Healing Deployment** (`self-healing-deployment/`) — Blue/green deployment pipeline, live SRE KPIs & rollback dashboard, and Rust health/logging CLI (`selfheal-rs`).
4. **Multi-Cloud Free Tier** (`multicloud-free-tier/`) — Provision and monitor free-tier servers with TTL auto-expiry across AWS, GCP, Azure, and Oracle Cloud.
5. **Study Brainrot Generator** (`study-brainrot-generator/`) — Generate short vertical captioned study videos from Wikipedia topics or local Markdown/text files.
6. **Minecraft Server GitOps** (`minecraft-server-gitops/`) — Declarative 24/7 Minecraft server management via Git, `server.properties` validator, verified backups, and Rust ops CLI (`mc-gitops-rs`).
7. **CI Cost Profiler & Auto-Optimizer** (`ci-cost-optimizer/`) — Profile GitHub Actions runner spend, detect wasted minutes (caching, triggers, concurrency, expensive OS runners, redundant matrices), and auto-generate YAML fixes via Python CLI, GitHub Action, browser workbench, or Rust CLI (`ci-cost-rs`).

Open the root `index.html` (or the site below) to pick any of the 7 tools from the launcher or via the `Ctrl+K` / `Cmd+K` command palette.

## The site

Served at [srinidevops.com/devshed](https://srinidevops.com/devshed/) from the Cloudflare Pages project `devshed`
([devshed.pages.dev](https://devshed.pages.dev/devshed/)). Every push to `main` deploys it.

| Setting | Value |
|---|---|
| Build command | `sh scripts/build-site.sh dist/devshed && cp cloudflare/_redirects cloudflare/_headers dist/` |
| Output directory | `dist` |
| Environment variable | `SKIP_DEPENDENCY_INSTALL=true` (otherwise Cloudflare runs `pip install` on the repo and the build fails) |
| Rollback | dashboard > Workers & Pages > devshed > Deployments > Rollback |

Fallback if the Git build is slow (it clones the ~1 GB of study videos): `deploy-cloudflare.yml` deploys with
wrangler from a sparse checkout. It needs the repo secrets
`CLOUDFLARE_API_TOKEN` (Pages: Edit) and `CLOUDFLARE_ACCOUNT_ID`.

Preview locally: `sh scripts/build-site.sh /tmp/site/devshed && python -m http.server -d /tmp/site`, then open
`http://localhost:8000/devshed/`.

## Local Development & Contributing

Install all Python tool dependencies and test/lint tools:

```sh
python -m pip install pytest==9.2.0 httpx==0.28.1 ruff==0.17.6 pyyaml==6.0.4 \
  -r browser-pdf-tools/requirements.txt \
  -r ci-cost-optimizer/requirements.txt \
  -r doc2md-action/requirements.txt \
  -r multicloud-free-tier/api/requirements.txt \
  -r self-healing-deployment/app/requirements.txt \
  -r study-brainrot-generator/requirements.txt
```

Run tests and linters locally:

- Python tests: `pytest -q`
- Python lint: `ruff check .`
- Rust workspace tests & lint: `cargo fmt --all -- --check && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace`
- JS syntax (`node --check` takes one file per call): `for f in shared/devshed-theme.js browser-pdf-tools/app.js doc2md-action/site/app.js multicloud-free-tier/api/app/static/app.js cloudflare/worker/index.js; do node --check "$f" || exit 1; done`
- Minecraft config: `cargo run -q -p mc-gitops-rs -- validate-props minecraft-server-gitops/config/server.properties && cargo run -q -p mc-gitops-rs -- validate-json minecraft-server-gitops/config/banned-players.json`
- Shell lint: `shellcheck -S warning scripts/*.sh minecraft-server-gitops/scripts/*.sh minecraft-server-gitops/scripts/runtime/*.sh multicloud-free-tier/api/bin/*.sh self-healing-deployment/scripts/*.sh`

Please use Conventional Commits PR titles (under 72 chars) and see [CONTRIBUTING.md](.github/CONTRIBUTING.md) and [SECURITY.md](.github/SECURITY.md) before opening a PR.
