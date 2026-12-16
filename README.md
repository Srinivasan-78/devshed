<p align="center"><img src="https://raw.githubusercontent.com/Srinivasan-78/devshed/main/.github/banner.png" alt="DevShed. Six tools: PDF tools, docs to Markdown, self-healing deploys, free cloud servers, study videos and a Minecraft server." width="100%" /></p>

# DevShed

Unified 6-in-1 developer & SRE utility suite, deployed on Cloudflare Pages:

1. **Browser PDF Tools** (`browser-pdf-tools/`) — Merge, split, and rearrange PDFs client-side.
2. **Doc2MD** (`doc2md-action/`) — Convert documents to Markdown in the browser or as a GitHub Action.
3. **Self-Healing Deployment** (`self-healing-deployment/`) — Blue/green deployment pipeline & rollback dashboard.
4. **Multi-Cloud Free Tier** (`multicloud-free-tier/`) — Provision and monitor free-tier servers across AWS, GCP, Azure, and Oracle Cloud.
5. **Study Brainrot Generator** (`study-brainrot-generator/`) — Generate short vertical captioned study videos from Wikipedia.
6. **Minecraft Server GitOps** (`minecraft-server-gitops/`) — Declarative 24/7 Minecraft server management via Git.

Open the root `index.html` (or the site below) to pick any of the 6 tools from one launcher.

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
python -m pip install pytest httpx ruff \
  -r browser-pdf-tools/requirements.txt \
  -r doc2md-action/requirements.txt \
  -r multicloud-free-tier/api/requirements.txt \
  -r self-healing-deployment/app/requirements.txt \
  -r study-brainrot-generator/requirements.txt
```

Run tests and linters locally:

- Tests: `pytest -q`
- Python lint: `ruff check .`
- JS syntax: `node --check shared/devshed-theme.js browser-pdf-tools/app.js doc2md-action/site/app.js multicloud-free-tier/api/app/static/app.js`
- Shell lint: `shellcheck -S warning scripts/*.sh minecraft-server-gitops/scripts/*.sh minecraft-server-gitops/scripts/runtime/*.sh multicloud-free-tier/api/bin/*.sh self-healing-deployment/scripts/*.sh`

Please use Conventional Commits PR titles (under 72 chars) and see [CONTRIBUTING.md](.github/CONTRIBUTING.md) and [SECURITY.md](.github/SECURITY.md) before opening a PR.
