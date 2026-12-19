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

STALE_ACTION_MIN_MAJOR: dict[str, int] = {
    "actions/checkout": 4,
    "actions/setup-node": 4,
    "actions/setup-python": 5,
    "actions/setup-go": 5,
    "actions/setup-java": 4,
    "actions/cache": 4,
    "actions/upload-artifact": 4,
    "actions/download-artifact": 4,
    "docker/build-push-action": 5,
}

MUTABLE_BRANCH_REFS = frozenset({"main", "master", "head", "latest", "dev", "develop"})

MACOS_SIGNALS = ("xcode", "xcodebuild", "xcrun", "pod ", "cocoapods", "brew ", "codesign", "notarytool", "macos", "darwin", ".dmg", ".app")
WINDOWS_SIGNALS = ("powershell", "pwsh", ".ps1", "choco ", "choco.exe", "ghaction-chocolatey", "winget", "msbuild", "msvc", "vswhere", "wix", "candle.exe", "light.exe", ".msi", "windows")
NON_MATRIX_JOB_KEYWORDS = (
    "lint",
    "typecheck",
    "type-check",
    "mypy",
    "pyright",
    "ruff",
    "eslint",
    "flake8",
    "pylint",
    "prettier",
    "black",
    "docs",
    "mkdocs",
    "sphinx",
    "typedoc",
    "javadoc",
)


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


def _is_commit_sha(ref: str) -> bool:
    return len(ref) in (40, 64) and all(c in "0123456789abcdefABCDEF" for c in ref)


def _parse_major_version(ref: str) -> int | None:
    stripped = ref.lstrip("vV")
    major_part = stripped.split(".", 1)[0]
    if major_part.isdigit():
        return int(major_part)
    return None


def _check_unpinned_action(uses: str) -> tuple[str, str] | None:
    """Return (reason, fix_hint) if `uses` is an unpinned third-party or stale action."""
    if not uses or uses.startswith("./") or uses.startswith("docker://"):
        return None
    if "@" not in uses:
        return (
            "has no version tag or commit SHA",
            f"Pin `{uses}` to a full 40-character commit SHA.",
        )

    action_name, ref_part = uses.split("@", 1)
    ref_clean = ref_part.strip()
    if not ref_clean:
        return (
            "has an empty version ref",
            f"Pin `{action_name}` to a full 40-character commit SHA.",
        )

    if _is_commit_sha(ref_clean):
        return None

    if ref_clean.lower() in MUTABLE_BRANCH_REFS:
        return (
            f"uses mutable branch ref `@{ref_clean}`",
            f"Pin `{action_name}` to a full 40-character commit SHA instead of `@{ref_clean}`.",
        )

    action_lower = action_name.lower()
    if action_lower.startswith(("actions/", "github/", "docker/")):
        min_major = STALE_ACTION_MIN_MAJOR.get(action_lower)
        if min_major is not None:
            major = _parse_major_version(ref_clean)
            if major is not None and major < min_major:
                return (
                    f"uses outdated major version `@{ref_clean}` (`@v{min_major}`+ recommended)",
                    f"Upgrade `{action_name}` to `@v{min_major}` or pin to a full commit SHA.",
                )
        return None

    return (
        f"uses mutable tag `@{ref_clean}` instead of a commit SHA",
        f"Pin `{action_name}` to a full 40-character commit SHA (e.g., `{action_name}@<sha> # {ref_clean}`).",
    )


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


def _is_lint_typecheck_docs_job(job_id: str, job: dict[str, Any], steps: list[dict[str, Any]]) -> bool:
    """Return True if the job appears to be a lint, typecheck, or docs job."""
    header = f"{job_id} {job.get('name') or ''}".lower()
    if any(kw in header for kw in NON_MATRIX_JOB_KEYWORDS):
        return True
    for step in steps:
        if not isinstance(step, dict):
            continue
        blob = f"{step.get('name') or ''} {step.get('run') or ''}".lower()
        if any(kw in blob for kw in NON_MATRIX_JOB_KEYWORDS):
            return True
    return False


def _matrix_expensive_oses(matrix: dict[str, Any]) -> set[str]:
    """Collect expensive OS families ('macos', 'windows') referenced in a matrix."""
    found: set[str] = set()

    def _scan(val: Any) -> None:
        if isinstance(val, str):
            low = val.lower()
            if "macos" in low:
                found.add("macos")
            if "windows" in low:
                found.add("windows")
        elif isinstance(val, list):
            for item in val:
                _scan(item)
        elif isinstance(val, dict):
            for v in val.values():
                _scan(v)

    _scan(matrix)
    return found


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
    cancel_val = concurrency.get("cancel-in-progress") if isinstance(concurrency, dict) else None
    has_cancel = (
        cancel_val is True
        or (
            isinstance(cancel_val, str)
            and (cancel_val.strip().lower() == "true" or "${{" in cancel_val)
        )
    )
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
            uses_base = uses.split("@", 1)[0].lower()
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

            # 3c-bis. Unpinned third-party action or stale major version
            unpinned = _check_unpinned_action(uses)
            if unpinned is not None:
                reason, fix_hint = unpinned
                findings.append(
                    Finding(
                        rule_id=RuleId.UNPINNED_ACTION,
                        severity=Severity.MEDIUM,
                        workflow_file=rel_path,
                        job_id=job_id,
                        title=f"Unpinned or stale action `{uses}` in `{job_id}`",
                        description=(
                            f"Step `uses: {uses}` {reason}. "
                            "Mutable tags and outdated major versions risk supply-chain drift and runner deprecation failures."
                        ),
                        estimated_monthly_minutes_saved=0.0,
                        estimated_monthly_dollars_saved=0.0,
                        auto_fixable=False,
                        fix_hint=fix_hint,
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

        # 3e. Redundant matrix waste (missing fail-fast: true, or multi-OS on lint/typecheck/docs)
        strategy = job.get("strategy")
        if isinstance(strategy, dict) and isinstance(strategy.get("matrix"), dict) and strategy["matrix"]:
            matrix = strategy["matrix"]
            fail_fast = strategy.get("fail-fast")
            lacks_fail_fast = fail_fast is not True
            expensive_oses = _matrix_expensive_oses(matrix)
            is_multi_os_non_runtime = bool(expensive_oses) and _is_lint_typecheck_docs_job(job_id, job, steps)

            if is_multi_os_non_runtime or lacks_fail_fast:
                reasons: list[str] = []
                hints: list[str] = []
                if is_multi_os_non_runtime:
                    os_list = ", ".join(sorted(expensive_oses))
                    reasons.append(
                        f"runs a multi-OS matrix ({os_list}) on a lint/typecheck/docs job"
                    )
                    hints.append("restrict `runs-on` / matrix to `ubuntu-latest`")
                if lacks_fail_fast:
                    reasons.append(
                        "sets `fail-fast: false`" if fail_fast is False else "omits explicit `fail-fast: true`"
                    )
                    hints.append("set `strategy.fail-fast: true`")

                if is_multi_os_non_runtime:
                    saved_min = round(runs_per_month * avg_job_min * 0.5, 1)
                    max_os_rate = max(RUNNER_RATES_USD[o] for o in expensive_oses)
                    saved_usd = round(saved_min * max_os_rate, 2)
                    severity = Severity.HIGH if "macos" in expensive_oses else Severity.MEDIUM
                else:
                    saved_min = round(runs_per_month * 0.10 * avg_job_min, 1)
                    saved_usd = round(saved_min * job_rate, 2)
                    severity = Severity.MEDIUM

                findings.append(
                    Finding(
                        rule_id=RuleId.REDUNDANT_MATRIX,
                        severity=severity,
                        workflow_file=rel_path,
                        job_id=job_id,
                        title=f"Matrix waste in `{job_id}` ({'; '.join(reasons)})",
                        description=(
                            f"Job `{job_id}` has a `strategy.matrix` that {' and '.join(reasons)}, "
                            "multiplying runner minutes unnecessarily."
                        ),
                        estimated_monthly_minutes_saved=saved_min,
                        estimated_monthly_dollars_saved=saved_usd,
                        auto_fixable=False,
                        fix_hint=f"In `jobs.{job_id}.strategy`, {' and '.join(hints)}.",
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
