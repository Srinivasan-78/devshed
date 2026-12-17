# Contributing to devshed

Thank you for considering contributing!

## Development Workflow

1. Fork the repository and create a feature branch from `main`.
2. Keep changes focused and well-tested.
3. Install Python dependencies (all six `requirements.txt` files plus `pytest`, `httpx`, and `ruff`):
   ```sh
   python -m pip install pytest httpx ruff \
     -r browser-pdf-tools/requirements.txt \
     -r ci-cost-optimizer/requirements.txt \
     -r doc2md-action/requirements.txt \
     -r multicloud-free-tier/api/requirements.txt \
     -r self-healing-deployment/app/requirements.txt \
     -r study-brainrot-generator/requirements.txt
   ```
4. Run tests and local lint checks before opening a PR:
   ```sh
   pytest -q
   ruff check .
   cargo fmt --all -- --check
   cargo clippy --workspace --all-targets -- -D warnings
   cargo test --workspace
   node --check shared/devshed-theme.js browser-pdf-tools/app.js doc2md-action/site/app.js multicloud-free-tier/api/app/static/app.js
   shellcheck -S warning scripts/*.sh minecraft-server-gitops/scripts/*.sh minecraft-server-gitops/scripts/runtime/*.sh multicloud-free-tier/api/bin/*.sh self-healing-deployment/scripts/*.sh
   ```
5. Ensure CI checks (linting, tests, CodeQL, secret scanning, and dependency review) pass.

## Pull Request Guidelines

- Use [Conventional Commits](https://www.conventionalcommits.org/) for PR titles (e.g. `feat:`, `fix:`, `docs:`, `test:`, `chore:`, `perf:`, `refactor:`) and keep them under 72 characters.
- Describe *what* changed and *why*.
- Link any related issues.
- Do not commit secrets, tokens, or local environment files.
