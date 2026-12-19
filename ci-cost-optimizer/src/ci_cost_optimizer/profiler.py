"""GitHub Actions live/historical run profiler."""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from .models import RUNNER_RATES_USD, ProfileSummary, WorkflowSpend, runner_os_family


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _run_duration_minutes(run: dict[str, Any]) -> float:
    start = _parse_iso(run.get("run_started_at") or run.get("created_at"))
    end = _parse_iso(run.get("updated_at"))
    if not start or not end or end < start:
        return 1.0
    return max((end - start).total_seconds() / 60.0, 0.1)


def profile_from_runs_data(
    runs: list[dict[str, Any]],
    repo: str,
    days: int = 30,
) -> ProfileSummary:
    """Compute a `ProfileSummary` from GitHub Actions workflow_runs JSON objects."""
    by_wf: dict[str, WorkflowSpend] = {}
    total_minutes = 0.0
    total_usd = 0.0
    total_wasted_usd = 0.0

    for run in runs:
        wf_name = str(run.get("name") or "Workflow")
        wf_path = str(run.get("path") or "")
        key = wf_path or wf_name

        if key not in by_wf:
            by_wf[key] = WorkflowSpend(
                workflow_name=wf_name,
                workflow_path=wf_path,
                total_runs=0,
                cancelled_runs=0,
                failed_runs=0,
                total_minutes=0.0,
                estimated_usd=0.0,
            )

        ws = by_wf[key]
        dur = _run_duration_minutes(run)
        # If run payload includes runner_os (or labels), use it; otherwise default ubuntu.
        os_fam = runner_os_family(run.get("runner_os") or "ubuntu-latest")
        rate = RUNNER_RATES_USD[os_fam]
        cost = dur * rate

        ws.total_runs += 1
        ws.total_minutes += dur
        ws.estimated_usd += cost
        ws.minutes_by_os[os_fam] = ws.minutes_by_os.get(os_fam, 0.0) + dur

        conclusion = str(run.get("conclusion") or "").lower()
        if conclusion == "cancelled":
            ws.cancelled_runs += 1
            ws.wasted_superseded_minutes += dur
            ws.wasted_superseded_usd += cost
            total_wasted_usd += cost
        elif conclusion in ("failure", "timed_out"):
            ws.failed_runs += 1

        total_minutes += dur
        total_usd += cost

    for ws in by_wf.values():
        ws.total_minutes = round(ws.total_minutes, 1)
        ws.estimated_usd = round(ws.estimated_usd, 2)
        ws.wasted_superseded_minutes = round(ws.wasted_superseded_minutes, 1)
        ws.wasted_superseded_usd = round(ws.wasted_superseded_usd, 2)

    scale = 30.0 / max(days, 1)
    workflows = sorted(by_wf.values(), key=lambda w: w.estimated_usd, reverse=True)
    return ProfileSummary(
        repo=repo,
        days_analyzed=days,
        total_runs=len(runs),
        total_minutes=round(total_minutes, 1),
        total_estimated_usd=round(total_usd, 2),
        monthly_projected_minutes=round(total_minutes * scale, 1),
        monthly_projected_usd=round(total_usd * scale, 2),
        wasted_superseded_usd=round(total_wasted_usd * scale, 2),
        workflows=workflows,
    )


_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def validate_repo_slug(repo: str) -> str:
    """Ensure `repo` is a strict `owner/repo` slug with no path traversal."""
    if not _REPO_RE.fullmatch(repo or "") or any(p in (".", "..") for p in repo.split("/")):
        raise ValueError(f"invalid repository slug {repo!r}; expected owner/repo")
    return repo


def _fetch_runs_page(
    repo: str,
    since: str,
    page: int,
    token: str | None,
    opener: urllib.request.OpenerDirector | None = None,
) -> dict[str, Any]:
    """Fetch a single page of workflow runs from GitHub."""
    validate_repo_slug(repo)
    endpoint = f"repos/{repo}/actions/runs?per_page=100&page={page}&created=%3E%3D{since}"
    if token:
        req = urllib.request.Request(
            f"https://api.github.com/{endpoint}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        open_fn = opener.open if opener is not None else urllib.request.urlopen
        with open_fn(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    res = subprocess.run(
        ["gh", "api", endpoint],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return json.loads(res.stdout)


def fetch_github_runs(repo: str, days: int = 30, max_pages: int = 3) -> list[dict[str, Any]]:
    """Fetch recent workflow runs for `owner/repo` via `gh api` or `GITHUB_TOKEN`."""
    validate_repo_slug(repo)
    if max_pages < 1:
        return []

    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    opener = urllib.request.build_opener() if token else None

    first_payload = _fetch_runs_page(repo, since, 1, token, opener=opener)
    runs: list[dict[str, Any]] = list(first_payload.get("workflow_runs") or [])
    if len(runs) < 100 or max_pages == 1:
        return runs

    total_count = first_payload.get("total_count")
    if isinstance(total_count, int) and total_count > 0:
        needed_pages = min(max_pages, (total_count + 99) // 100)
    else:
        needed_pages = max_pages

    remaining_pages = list(range(2, needed_pages + 1))
    if not remaining_pages:
        return runs

    with ThreadPoolExecutor(max_workers=min(4, len(remaining_pages))) as executor:
        payloads = list(
            executor.map(
                lambda p: _fetch_runs_page(repo, since, p, token, opener=opener),
                remaining_pages,
            )
        )

    for payload in payloads:
        batch = payload.get("workflow_runs") or []
        runs.extend(batch)
        if len(batch) < 100:
            break

    return runs


def profile_repo(repo: str, days: int = 30) -> ProfileSummary:
    """Fetch and profile recent GitHub Actions runs for `owner/repo`."""
    runs = fetch_github_runs(repo, days=days)
    return profile_from_runs_data(runs, repo=repo, days=days)
