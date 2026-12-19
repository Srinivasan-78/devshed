# CI Cost Profiler & Auto-Optimizer

Find wasted GitHub Actions runner minutes and auto-generate safe YAML fixes with measurable **$/month ROI**.

## What It Detects & Auto-Fixes

1. **Missing Dependency & Docker Layer Caching**
   - Detects `actions/setup-node`, `actions/setup-python`, `actions/setup-java` without `cache:` (or `actions/cache`), and `docker/build-push-action` without `type=gha` layer caching. `actions/setup-go` v4+ caches by default and is not flagged.
2. **Unfiltered Workflow Triggers**
   - Detects `on.push` / `on.pull_request` without `paths` or `paths-ignore` so README/docs edits don't trigger full test suites.
3. **Missing Concurrency Cancellation**
   - Detects PR/push workflows with no `concurrency` group at all (an explicit one, even `cancel-in-progress: false`, is left alone). Only `pull_request`-only workflows are marked auto-fixable.
4. **Expensive Runner OS (`macos-latest` / `windows-latest`)**
   - Flags `macos-latest` (10x cost, \$0.080/min) and `windows-latest` (2x cost, \$0.016/min) jobs that don't run OS-specific steps, recommending `ubuntu-latest` (\$0.008/min).
5. **Missing Job Timeouts**
   - Flags jobs without `timeout-minutes` (which default to 360 minutes / 6 hours on GitHub Actions). No dollar estimate is attached: hung-run frequency can't be known from YAML.
6. **Multi-OS matrix on lint/typecheck/docs jobs**
   - `fail-fast` is not flagged: GitHub defaults it to `true`.

Savings are estimates. With `--repo`, observed spend uses run **wall-clock** minutes (not billed job minutes), priced by each workflow's `runs-on` from the local checkout; history beyond 300 runs is truncated with a warning.

## Quickstart

```bash
pip install -e .

# Static analysis + monthly ROI estimate
ci-cost analyze .

# Calibrate savings against real GitHub Actions run history
ci-cost analyze . --repo owner/repo --days 30 --format markdown

# Preview auto-generated YAML patches
ci-cost optimize .

# Apply optimizations in-place
ci-cost optimize . --apply
```

### What `optimize --apply` / `open-pr` change

Edits are written by inserting new lines into the original file: every existing byte (comments, quoting, flow lists, folded scalars, indentation, CRLF line endings, BOM, `---`) is kept, and a fix that cannot be written as inserted lines (e.g. into a flow-style `with: {...}`) is skipped. By default only safe fixes are applied:

- `timeout-minutes: 20` on jobs without one, right after a single-line `runs-on:`.
- `cache:` on `setup-node` / `setup-python` / `setup-java`, only when the action's default lookup will find a file: a single root lockfile for node (`package-lock.json` npm, `yarn.lock` yarn, `pnpm-lock.yaml` pnpm, the last only if a `pnpm/action-setup` step runs earlier in the job), a `requirements.txt` or `pyproject.toml` anywhere in the repo for pip (setup-python's `**/` default; `requirements-dev.txt` alone does not count; `node_modules`, `.venv`, `vendor` and `.git` are ignored), root `pom.xml` (maven) or `build.gradle*` (gradle). Otherwise the step is left alone.
- `cache-from/cache-to: type=gha` on `docker/build-push-action`, only when the job runs `docker/setup-buildx-action`.

Jobs whose `runs-on` is a list, a runner group, an `${{ }}` expression, or contains `self-hosted` are never touched.

Riskier rewrites are opt-in flags:

| Flag | Effect | Risk it guards against |
|---|---|---|
| `--os-switch` | Moves windows/macOS jobs to `ubuntu-latest`, only if no OS-specific steps are detected and every `run:` step uses `shell: bash` (step or job `defaults.run.shell`) | `pwsh` is the Windows default shell; scripts break on Linux |
| `--paths-ignore` | Adds `paths-ignore: ['**.md', 'docs/**', 'LICENSE']` to unfiltered `push`/`pull_request` in a block-mapping `on:` (`on: push` / `on: [push]` are left alone: they cannot gain a filter without rewriting the line) | A skipped required check stays "pending" and blocks merges |
| `--cancel-in-progress` | Only for workflows triggered by `pull_request` alone and with no `concurrency` anywhere: adds `concurrency: { group: ${{ github.workflow }}-${{ github.event.pull_request.number }}, cancel-in-progress: true }` | Push, schedule and `pull_request_target` runs (and any existing concurrency setting) are never touched, so no default-branch run is cancelled |

`--no-os-switch` is still accepted for compatibility and does nothing (OS switching is already off).

`--os-switch` is the only fix that edits an existing line: it swaps the `runs-on` value in place.

`optimize` keeps going when one workflow file fails to read or parse: it reports the file on stderr and exits 1 at the end.

The Rust binary (`ci-cost-rs`) gives the same `analyze` findings, but `ci-cost-rs optimize` is a preview of only two fixes: `timeout-minutes` and the Docker `type=gha` cache (with buildx). It does not add dependency `cache:` or any opt-in rewrite, it may list a fix the Python writer skips (flow-style `with: {...}`), and it refuses `--apply` because its YAML emitter drops comments.

## GitHub Action Usage

The action lives in a subdirectory of the `devshed` monorepo. Pin it to the [latest release](https://github.com/Srinivasan-78/devshed/releases/latest) tag (or, better, that tag's commit SHA); the inputs below need a release newer than v0.7.2. It reads workflow files from disk, so `actions/checkout` must run first.

```yaml
steps:
  - uses: actions/checkout@v4
  - uses: Srinivasan-78/devshed/ci-cost-optimizer@vX.Y.Z  # latest release tag, or its commit SHA
    with:
      path: .
      format: markdown
      fail-on-findings: "false"
```

| Input | Default | Description |
|---|---|---|
| `path` | `.` | Repository root to scan (`.github/workflows/*.yml`). Must not start with `-`. |
| `format` | `markdown` | `markdown`, `text`, or `json`. Markdown is also written to the job's step summary. |
| `fail-on-findings` | `false` | `true` fails the step when any finding is reported. The report and step summary are still written first. |

The action only analyzes; it never edits workflows. Use the CLI (`ci-cost optimize` / `open-pr`) to apply fixes.

The action uses `actions/setup-python@v7`, which runs on Node 24. GitHub-hosted runners are fine; self-hosted runners need a runner version that supports `node24` actions.
