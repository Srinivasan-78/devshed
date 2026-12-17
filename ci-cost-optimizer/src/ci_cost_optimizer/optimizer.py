"""Auto-optimizer: generates safe YAML patches and unified diffs for workflows."""

from __future__ import annotations

import copy
import difflib
from pathlib import Path
from typing import Any

import yaml

from .analyzer import (
    DEPENDENCY_SETUP_ACTIONS,
    _job_has_os_requirement,
    _job_uses_actions_cache,
    get_triggers,
)
from .models import runner_os_family

DEFAULT_PATHS_IGNORE = ["**.md", "docs/**", "LICENSE"]


def _normalize_on_key(data: dict[str, Any]) -> dict[str, Any]:
    """Convert YAML 1.1 `True` key back to string `'on'` before dumping."""
    out: dict[str, Any] = {}
    for k, v in data.items():
        key = "on" if k is True else k
        out[key] = v
    return out


def optimize_workflow_dict(
    data: dict[str, Any],
    *,
    include_os_switch: bool = True,
    default_timeout_minutes: int = 20,
) -> tuple[dict[str, Any], list[str]]:
    """Return an optimized copy of workflow dict and a list of applied change descriptions."""
    wf = _normalize_on_key(copy.deepcopy(data))
    changes: list[str] = []

    triggers = get_triggers(wf)
    has_pr_or_push = any(t in triggers for t in ("pull_request", "pull_request_target", "push"))

    # 1. Add concurrency block if missing
    if has_pr_or_push:
        conc = wf.get("concurrency")
        cancel_val = conc.get("cancel-in-progress") if isinstance(conc, dict) else None
        has_cancel = (
            cancel_val is True
            or (
                isinstance(cancel_val, str)
                and (cancel_val.strip().lower() == "true" or "${{" in cancel_val)
            )
        )
        if not has_cancel:
            if isinstance(conc, dict):
                conc.setdefault("group", "${{ github.workflow }}-${{ github.ref }}")
                conc["cancel-in-progress"] = True
            elif isinstance(conc, str) and conc.strip():
                wf["concurrency"] = {
                    "group": conc.strip(),
                    "cancel-in-progress": True,
                }
            else:
                wf["concurrency"] = {
                    "group": "${{ github.workflow }}-${{ github.ref }}",
                    "cancel-in-progress": True,
                }
            changes.append("Added concurrency.cancel-in-progress: true")

    # 2. Add paths-ignore on unfiltered push / pull_request triggers
    if "on" in wf:
        raw_on = wf["on"]
        if isinstance(raw_on, str) and raw_on in ("push", "pull_request"):
            wf["on"] = {raw_on: {"paths-ignore": list(DEFAULT_PATHS_IGNORE)}}
            changes.append(f"Added paths-ignore filter to on.{raw_on}")
        elif isinstance(raw_on, list):
            if any(str(item) in ("push", "pull_request") for item in raw_on):
                new_on: dict[str, Any] = {}
                for item in raw_on:
                    name = str(item)
                    if name in ("push", "pull_request"):
                        new_on[name] = {"paths-ignore": list(DEFAULT_PATHS_IGNORE)}
                        changes.append(f"Added paths-ignore filter to on.{name}")
                    else:
                        new_on[name] = {}
                wf["on"] = new_on
        elif isinstance(raw_on, dict):
            for trig in ("push", "pull_request"):
                if trig in raw_on:
                    cfg = raw_on[trig]
                    if cfg is None:
                        raw_on[trig] = {"paths-ignore": list(DEFAULT_PATHS_IGNORE)}
                        changes.append(f"Added paths-ignore filter to on.{trig}")
                    elif isinstance(cfg, dict) and "paths" not in cfg and "paths-ignore" not in cfg:
                        cfg["paths-ignore"] = list(DEFAULT_PATHS_IGNORE)
                        changes.append(f"Added paths-ignore filter to on.{trig}")

    # 3. Optimize jobs
    jobs = wf.get("jobs")
    if isinstance(jobs, dict):
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            steps = job.get("steps")
            if not isinstance(steps, list):
                steps = []

            # 3a. Switch expensive runner OS to ubuntu-latest if no OS-specific steps
            runs_on = job.get("runs-on")
            os_fam = runner_os_family(runs_on)
            if include_os_switch and os_fam in ("macos", "windows") and not _job_has_os_requirement(steps, os_fam):
                job["runs-on"] = "ubuntu-latest"
                changes.append(f"Switched jobs.{job_id}.runs-on from {runs_on} to ubuntu-latest")

            # 3b. Dependency & Docker caching
            has_cache = _job_uses_actions_cache(steps)
            for step in steps:
                if not isinstance(step, dict):
                    continue
                uses = str(step.get("uses") or "")
                uses_base = uses.split("@", 1)[0].lower()

                if uses_base in DEPENDENCY_SETUP_ACTIONS and not has_cache:
                    cache_val, _ = DEPENDENCY_SETUP_ACTIONS[uses_base]
                    if step.get("with") is None:
                        step["with"] = {}
                    with_cfg = step["with"]
                    if isinstance(with_cfg, dict) and not with_cfg.get("cache"):
                        with_cfg["cache"] = cache_val
                        changes.append(f"Enabled cache: {cache_val} on {uses_base} in {job_id}")

                if uses_base == "docker/build-push-action":
                    if step.get("with") is None:
                        step["with"] = {}
                    with_cfg = step["with"]
                    if isinstance(with_cfg, dict) and not (
                        with_cfg.get("cache-from") or with_cfg.get("cache-to")
                    ):
                        with_cfg["cache-from"] = "type=gha"
                        with_cfg["cache-to"] = "type=gha,mode=max"
                        changes.append(f"Enabled GHA Docker layer cache in {job_id}")

            # 3c. Add timeout-minutes if missing
            if "timeout-minutes" not in job:
                job["timeout-minutes"] = default_timeout_minutes
                changes.append(f"Set timeout-minutes: {default_timeout_minutes} on jobs.{job_id}")

    return wf, changes


def optimize_workflow_file(
    path: Path,
    *,
    apply: bool = False,
    include_os_switch: bool = True,
) -> tuple[str, list[str]]:
    """Generate a unified diff for `path`, and optionally write the optimized YAML."""
    original_text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(original_text)
    if not isinstance(data, dict):
        return "", []

    optimized, changes = optimize_workflow_dict(data, include_os_switch=include_os_switch)
    if not changes:
        return "", []

    new_text = yaml.safe_dump(optimized, sort_keys=False, default_flow_style=False)
    diff = "".join(
        difflib.unified_diff(
            original_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{path.name}",
            tofile=f"b/{path.name}",
        )
    )
    if apply:
        path.write_text(new_text, encoding="utf-8")
    return diff, changes
