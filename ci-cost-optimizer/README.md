# CI Cost Profiler & Auto-Optimizer

Find wasted GitHub Actions runner minutes and auto-generate safe YAML fixes with measurable **$/month ROI**.

## What It Detects & Auto-Fixes

1. **Missing Dependency & Docker Layer Caching**
   - Detects `actions/setup-node`, `actions/setup-python`, `actions/setup-go`, `actions/setup-java` without `cache:` (or `actions/cache`), and `docker/build-push-action` without `type=gha` layer caching.
2. **Unfiltered Workflow Triggers**
   - Detects `on.push` / `on.pull_request` without `paths` or `paths-ignore` so README/docs edits don't trigger full test suites.
3. **Missing Concurrency Cancellation**
   - Detects PR/push workflows missing `concurrency.cancel-in-progress: true`, stopping superseded builds immediately on new commits.
4. **Expensive Runner OS (`macos-latest` / `windows-latest`)**
   - Flags `macos-latest` (10x cost, \$0.080/min) and `windows-latest` (2x cost, \$0.016/min) jobs that don't run OS-specific steps, recommending `ubuntu-latest` (\$0.008/min).
5. **Missing Job Timeouts**
   - Flags jobs without `timeout-minutes` (which default to 360 minutes / 6 hours on GitHub Actions).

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

## GitHub Action Usage

```yaml
- uses: Srinivasan-78/ci-cost-optimizer@v0.1.0
  with:
    format: markdown
```

The action uses `actions/setup-python@v7`, which runs on Node 24. GitHub-hosted runners are fine; self-hosted runners need a runner version that supports `node24` actions.
