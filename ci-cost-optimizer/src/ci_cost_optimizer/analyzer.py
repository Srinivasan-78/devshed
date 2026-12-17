"""Static YAML analyzer for GitHub Actions cost waste."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .models import (
    DEFAULT_AVG_JOB_MINUTES,
    DEFAULT_RUNS_PER_MONTH,
    RUNNER_RATES_USD,
    Finding,
    ProfileSummary,
    RuleId,
    Severity,
    rate_for_runs_on,
    runner_os_family,
)

DEPENDENCY_SETUP_ACTIONS: dict[str, tuple[str, str]] = {
    "actions/setup-node": ("npm", "node_modules / npm"),
    "actions/setup-python": ("pip", "pip"),
    "actions/setup-go": ("true", "Go modules"),
    "actions/setup-java": ("maven", "Maven/Gradle"),
}

MACOS_SIGNALS = ("xcode", "xcodebuild", "xcrun", "pod ", "cocoapods", "brew ", "codesign", "notarytool", "macos", "darwin", ".dmg", ".app")
WINDOWS_SIGNALS = ("powershell", "pwsh", ".ps1", "choco ", "winget", "msbuild", "msvc", "vswhere", "wix", "candle.exe", "light.exe", ".msi", "windows")


def get_triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    """Return the normalized `on:` trigger mapping (handling YAML 1.1 `True` key)."""
    raw = workflow.get("on")
    if raw is None and True in workflow:
        raw = workflow[True]
    if isinstance(raw, str):
        return {raw: {}}
    if isinstance(raw, list):
        return {str(k): {} for k in raw}
    if isinstance(raw, dict):
        return raw
    return {}


def _job_uses_actions_cache(steps: list[dict[str, Any]]) -> bool:
    for step in steps:
        uses = str(step.get("uses") or "").lower()
        if uses.startswith("actions/cache") or uses.startswith("swatinem/rust-cache"):
            return True
    return False


def _job_has_os_requirement(steps: list[dict[str, Any]], os_family: str) -> bool:
    signals = MACOS_SIGNALS if os_family == "macos" else WINDOWS_SIGNALS
    for step in steps:
        blob = " ".join(
            str(step.get(k) or "")
            for k in ("name", "run", "uses", "shell")
        ).lower()
        if any(sig in blob for sig in signals):
            return True
    return False


def _estimate_job_baseline(
    workflow_name: str,
    workflow_rel: str,
    profile: ProfileSummary | None,
) -> tuple[float, float]:
    """Return (runs_per_month, avg_minutes_per_run) calibrated by profile if available."""
    if profile:
        for wf in profile.workflows:
            if wf.workflow_path.endswith(workflow_rel) or wf.workflow_name == workflow_name:
                scale = 30.0 / max(profile.days_analyzed, 1)
                runs_mo = max(wf.total_runs * scale, 1.0)
                avg_min = max(wf.total_minutes / max(wf.total_runs, 1), 1.0)
                return runs_mo, avg_min
    return float(DEFAULT_RUNS_PER_MONTH), DEFAULT_AVG_JOB_MINUTES


def analyze_workflow_file(
    path: Path,
    repo_root: Path,
    profile: ProfileSummary | None = None,
) -> list[Finding]:
    """Analyze a single workflow YAML file for cost optimization opportunities."""
    try:
        rel_path = path.relative_to(repo_root).as_posix()
    except ValueError:
        rel_path = path.as_posix()

    content = path.read_text(encoding="utf-8")
    data = yaml.safe_load(content)
    if not isinstance(data, dict):
        return []

    findings: list[Finding] = []
    workflow_name = str(data.get("name") or path.stem)
    triggers = get_triggers(data)
    jobs = data.get("jobs")
    if not isinstance(jobs, dict):
        return findings

    runs_per_month, avg_job_min = _estimate_job_baseline(workflow_name, rel_path, profile)

    # Determine dominant runner rate in this workflow for workflow-level estimates.
    job_rates = [rate_for_runs_on(j.get("runs-on")) for j in jobs.values() if isinstance(j, dict)]
    avg_rate = sum(job_rates) / max(len(job_rates), 1)

    # 1. Missing concurrency block on push/pull_request workflows
    has_pr_or_push = any(t in triggers for t in ("pull_request", "pull_request_target", "push"))
    concurrency = data.get("concurrency")
    has_cancel = isinstance(concurrency, dict) and bool(concurrency.get("cancel-in-progress"))
    if has_pr_or_push and not has_cancel:
        # Assume ~15% of PR/push runs are superseded by rapid follow-up commits.
        saved_min = round(runs_per_month * 0.15 * avg_job_min, 1)
        saved_usd = round(saved_min * avg_rate, 2)
        findings.append(
            Finding(
                rule_id=RuleId.MISSING_CONCURRENCY,
                severity=Severity.HIGH if saved_usd >= 5 else Severity.MEDIUM,
                workflow_file=rel_path,
                job_id=None,
                title="Missing concurrency cancel-in-progress block",
                description=(
                    "Workflow runs on push/pull_request without `concurrency.cancel-in-progress`. "
                    "Pushing quick fixes leaves outdated builds burning runner minutes."
                ),
                estimated_monthly_minutes_saved=saved_min,
                estimated_monthly_dollars_saved=saved_usd,
                auto_fixable=True,
                fix_hint="Add `concurrency: { group: ..., cancel-in-progress: true }` at workflow root.",
            )
        )

    # 2. Unfiltered push / pull_request triggers (docs/README edits trigger full CI)
    for trig_name in ("push", "pull_request"):
        if trig_name in triggers:
            trig_cfg = triggers[trig_name]
            has_path_filter = isinstance(trig_cfg, dict) and (
                "paths" in trig_cfg or "paths-ignore" in trig_cfg
            )
            if not has_path_filter:
                # Assume ~10% of commits only touch docs/README/markdown.
                saved_min = round(runs_per_month * 0.10 * avg_job_min, 1)
                saved_usd = round(saved_min * avg_rate, 2)
                findings.append(
                    Finding(
                        rule_id=RuleId.UNFILTERED_TRIGGERS,
                        severity=Severity.MEDIUM,
                        workflow_file=rel_path,
                        job_id=None,
                        title=f"Unfiltered `{trig_name}` trigger runs on docs/README edits",
                        description=(
                            f"`on.{trig_name}` has no `paths` or `paths-ignore` filter, so edits to "
                            "READMEs, markdown, or docs trigger the full workflow."
                        ),
                        estimated_monthly_minutes_saved=saved_min,
                        estimated_monthly_dollars_saved=saved_usd,
                        auto_fixable=True,
                        fix_hint=f"Add `paths-ignore: ['**.md', 'docs/**']` under `on.{trig_name}`.",
                    )
                )
                break  # One finding per workflow for trigger filtering

    # 3. Job-level checks
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            steps = []
        runs_on = job.get("runs-on")
        os_family = runner_os_family(runs_on)
        job_rate = rate_for_runs_on(runs_on)
        has_explicit_cache = _job_uses_actions_cache(steps)

        # 3a. Expensive runner OS (macos / windows -> ubuntu)
        if os_family in ("macos", "windows") and not _job_has_os_requirement(steps, os_family):
            ubuntu_rate = RUNNER_RATES_USD["ubuntu"]
            saved_usd = round(runs_per_month * avg_job_min * (job_rate - ubuntu_rate), 2)
            findings.append(
                Finding(
                    rule_id=RuleId.EXPENSIVE_RUNNER_OS,
                    severity=Severity.HIGH if os_family == "macos" else Severity.MEDIUM,
                    workflow_file=rel_path,
                    job_id=job_id,
                    title=f"Job `{job_id}` uses `{runs_on}` without OS-specific steps",
                    description=(
                        f"`{runs_on}` costs ${job_rate:.3f}/min vs $0.008/min for `ubuntu-latest` "
                        f"({int(job_rate / ubuntu_rate)}x multiplier). No {os_family}-only tools were detected."
                    ),
                    estimated_monthly_minutes_saved=0.0,
                    estimated_monthly_dollars_saved=saved_usd,
                    auto_fixable=True,
                    fix_hint=f"Switch `jobs.{job_id}.runs-on` from `{runs_on}` to `ubuntu-latest`.",
                )
            )

        # 3b. Dependency caching
        for step in steps:
            if not isinstance(step, dict):
                continue
            uses = str(step.get("uses") or "")
            uses_base = uses.split("@", 1)[0]
            with_cfg = step.get("with") if isinstance(step.get("with"), dict) else {}

            if uses_base in DEPENDENCY_SETUP_ACTIONS and not has_explicit_cache:
                default_cache_val, label = DEPENDENCY_SETUP_ACTIONS[uses_base]
                if not with_cfg.get("cache"):
                    saved_min = round(runs_per_month * avg_job_min * 0.35, 1)
                    saved_usd = round(saved_min * job_rate, 2)
                    findings.append(
                        Finding(
                            rule_id=RuleId.MISSING_DEPENDENCY_CACHE,
                            severity=Severity.HIGH if saved_usd >= 5 else Severity.MEDIUM,
                            workflow_file=rel_path,
                            job_id=job_id,
                            title=f"Missing {label} dependency cache in `{job_id}`",
                            description=(
                                f"`{uses_base}` is used without `with.cache` or `actions/cache`. "
                                "Enabling dependency caching typically cuts install time by 35-50%."
                            ),
                            estimated_monthly_minutes_saved=saved_min,
                            estimated_monthly_dollars_saved=saved_usd,
                            auto_fixable=True,
                            fix_hint=f"Set `with.cache: '{default_cache_val}'` on `{uses_base}`.",
                        )
                    )

            # 3c. Docker layer caching
            if uses_base == "docker/build-push-action":
                if not (with_cfg.get("cache-from") or with_cfg.get("cache-to")):
                    saved_min = round(runs_per_month * avg_job_min * 0.45, 1)
                    saved_usd = round(saved_min * job_rate, 2)
                    findings.append(
                        Finding(
                            rule_id=RuleId.MISSING_DOCKER_CACHE,
                            severity=Severity.HIGH,
                            workflow_file=rel_path,
                            job_id=job_id,
                            title=f"Missing Docker layer cache in `{job_id}`",
                            description=(
                                "`docker/build-push-action` has no `cache-from` / `cache-to` configured. "
                                "Using `type=gha` layer caching prevents rebuilding unchanged layers."
                            ),
                            estimated_monthly_minutes_saved=saved_min,
                            estimated_monthly_dollars_saved=saved_usd,
                            auto_fixable=True,
                            fix_hint="Add `cache-from: type=gha` and `cache-to: type=gha,mode=max`.",
                        )
                    )

        # 3d. Missing timeout-minutes (defaults to 360 min = 6h!)
        if "timeout-minutes" not in job:
            # Conservative estimate: 1 hung run every 2 months saved at 120m -> 60m/mo
            saved_min = 60.0
            saved_usd = round(saved_min * job_rate, 2)
            findings.append(
                Finding(
                    rule_id=RuleId.MISSING_TIMEOUT,
                    severity=Severity.LOW,
                    workflow_file=rel_path,
                    job_id=job_id,
                    title=f"Job `{job_id}` has no `timeout-minutes` (defaults to 360m)",
                    description=(
                        "Without `timeout-minutes`, a hung test or network call burns up to 6 hours "
                        "of runner billing before GitHub cancels it."
                    ),
                    estimated_monthly_minutes_saved=saved_min,
                    estimated_monthly_dollars_saved=saved_usd,
                    auto_fixable=True,
                    fix_hint=f"Set `timeout-minutes: 20` on `jobs.{job_id}`.",
                )
            )

    return findings


def analyze_repo(
    repo_root: Path,
    profile: ProfileSummary | None = None,
) -> tuple[int, list[Finding]]:
    """Scan `.github/workflows/*.{yml,yaml}` in `repo_root` and return (count, findings)."""
    wf_dir = repo_root / ".github" / "workflows"
    if not wf_dir.is_dir():
        return 0, []

    files = sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml")))
    all_findings: list[Finding] = []
    for wf in files:
        all_findings.extend(analyze_workflow_file(wf, repo_root, profile=profile))
    return len(files), all_findings
