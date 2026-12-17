# DevShed Architecture Analysis

## 1. Static Site Routing & Deployment (`srinidevops.com/devshed/`)

DevShed is served as a static site under the `/devshed/` path prefix so that relative links, iframe embeds, and asset paths resolve identically on both `devshed.pages.dev/devshed/` and `srinidevops.com/devshed/`.

### Request & Deployment Flow

```text
Visitor -> srinidevops.com/devshed/*
             └─ srinidevops-router (Cloudflare Worker)
                  ├─ /devshed/api/*  -> devshed-edge-api Worker (Edge Companion API)
                  └─ /devshed/*      -> devshed.pages.dev/devshed/* (Cloudflare Pages)
```

1. **Staging (`scripts/build-site.sh`)**:
   - Copies only the frontend-served directories (`index.html`, `shared/`, `panels/`, `browser-pdf-tools/`, `doc2md-action/site/`, `self-healing-deployment/dashboard/`, `self-healing-deployment/deployment_log/`, and `minecraft-server-gitops/config/`) into `dist/devshed/`.
   - Keeps heavy backend code, Python virtualenvs, Rust target directories, and ~1 GB of `study-brainrot-generator` media out of the Pages artifact.
2. **CI/CD (`.github/workflows/deploy-cloudflare.yml`)**:
   - Manual `workflow_dispatch` workflow using `sparse-checkout` to fetch only the served folders and `cloudflare/` config.
   - Runs `sh scripts/build-site.sh dist/devshed`, copies `cloudflare/_redirects` and `cloudflare/_headers` into `dist/`, and deploys `dist/` via `wrangler pages deploy` (`--project-name devshed`).
   - `main` deploys to production; feature branches deploy to `<branch>.devshed.pages.dev/devshed/`.
3. **Redirects & Headers (`cloudflare/_redirects`, `cloudflare/_headers`)**:
   - `_redirects` issues `/ /devshed/ 302` so direct visits to the bare `devshed.pages.dev` root land on `/devshed/`.
   - `_headers` sets:
     - `Content-Security-Policy`: restricts scripts to `'self'`, `'unsafe-inline'`, `'wasm-unsafe-eval'`, `blob:`, and pinned CDN origins (`cdnjs.cloudflare.com`, `cdn.jsdelivr.net`, `cdn.sheetjs.com`, `static.cloudflareinsights.com`); allows `connect-src 'self' data: blob: https: http://localhost:* http://127.0.0.1:*` for user-configured health endpoints and GitHub API calls.
     - `X-Frame-Options: SAMEORIGIN` and `frame-ancestors 'self'` so the root launcher (`index.html`) can host tool panels in same-origin iframes.
     - `Cache-Control: public, max-age=31536000, immutable` for `/devshed/shared/fonts/*`.

---

## 2. Where Lighter Codebases & Runtimes Win

| Layer | Heavy / Traditional Approach | Lighter Alternative in DevShed | Concrete Win |
| :--- | :--- | :--- | :--- |
| **HTTP Service & Health Gate** | `self-healing-deployment/app/Dockerfile`: `python:3.15.3-slim` + `fastapi` + `uvicorn[standard]` (~150 MB+ image, Python interpreter startup) | `selfheal-rs` (`self-healing-deployment/rust/`): sync `std::net::TcpListener` + `ureq` + `serde_json` compiled in multi-stage `Dockerfile.rust` onto `debian:bookworm-slim` | ~20 MB runtime image, sub-10 ms cold start, no pip/interpreter CVE surface |
| **CI Workflow Analyzer** | `ci-cost-optimizer/` Python CLI (`pyyaml`, requires Python runtime + `pip install`) | `ci-cost-rs` (`ci-cost-optimizer/rust/`): `clap` + `yaml-rust2` + `serde_json` in multi-stage `ci-cost-optimizer/Dockerfile` | Single static binary drop-in for CI runners with zero Python setup |
| **Doc2MD CLI** | `doc2md-action/src/convert.py` (Python + `requirements.txt`) | `doc2md-rs` (`doc2md-action/rust/`): `clap` + `regex` + `serde_json` | Faster Markdown compaction & `llms.txt` generation in GitHub Actions |
| **Edge API & CORS Proxy** | Always-on backend server (FastAPI/Express container) for URL fetching, GitHub API caching, health probing, and badges | `cloudflare/worker/index.js`: zero-dependency ES Module Cloudflare Worker | Runs on V8 isolates at the nearest PoP (`request.cf?.colo`), ~0 ms cold start, built-in `caches.default` edge caching, zero idle cost |
| **Browser-Side Processing** | Heavy CDN bundles (`tesseract.js`, `xlsx.full.min.js`, `mammoth`, `turndown`) | Native Web APIs (`crypto.subtle`, `Canvas` 2D, `fetch`, `URL`, `TextEncoder`, `Blob`) | Zero external network round-trips, no SRI hash churn, smaller payload; reserve CDNs strictly for specialized formats (`pdf-lib`, `pdf.js`, `jszip`) |
