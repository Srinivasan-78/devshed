# DevShed

Unified 6-in-1 developer & SRE utility suite deployed via GitHub Pages:

1. **Browser PDF Tools** (`browser-pdf-tools/`) — Merge, split, and rearrange PDFs client-side.
2. **Doc2MD** (`doc2md-action/`) — Convert documents to Markdown in the browser or as a GitHub Action.
3. **Self-Healing Deployment** (`self-healing-deployment/`) — Blue/green deployment pipeline & rollback dashboard.
4. **Multi-Cloud Free Tier** (`multicloud-free-tier/`) — Provision and monitor free-tier servers across AWS, GCP, Azure, and Oracle Cloud.
5. **Study Brainrot Generator** (`study-brainrot-generator/`) — Generate short vertical captioned study videos from Wikipedia.
6. **Minecraft Server GitOps** (`minecraft-server-gitops/`) — Declarative 24/7 Minecraft server management via Git.

Open the root `index.html` (or the GitHub Pages URL) to pick any of the 6 tools from one launcher.

## The site

Live at [srinidevops.com/devshed](https://srinidevops.com/devshed/) (still also on GitHub Pages until the move is
finished). `scripts/build-site.sh <out-dir>` copies the served files; both deploys use it.

| | GitHub Pages | Cloudflare Pages |
|---|---|---|
| Workflow | `pages.yml`, on push to main | `deploy-cloudflare.yml`, run by hand (Actions > Run workflow) |
| Output | `_site/` | `dist/devshed/` + `cloudflare/_redirects`, `_headers` at `dist/` |
| Branches | main only | main = production; any other branch = preview at `<branch>.devshed.pages.dev/devshed/` |
| Rollback | re-run an older commit | dashboard > Workers & Pages > devshed > Deployments > Rollback |

Cloudflare needs the repo secrets `CLOUDFLARE_API_TOKEN` (Pages: Edit) and `CLOUDFLARE_ACCOUNT_ID`, and a Pages
project named `devshed` (create it once: `npx wrangler pages project create devshed --production-branch main`).
The workflow checks out only the served folders, so the study-video files never download.

Preview locally: `sh scripts/build-site.sh /tmp/site/devshed && python -m http.server -d /tmp/site`, then open
`http://localhost:8000/devshed/`.
