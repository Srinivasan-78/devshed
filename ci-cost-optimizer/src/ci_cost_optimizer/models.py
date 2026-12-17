"""Data models and GitHub Actions pricing constants."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

# Standard GitHub-hosted runner per-minute USD rates (private-repo / overage billing).
RUNNER_RATES_USD: dict[str, float] = {
    "ubuntu": 0.008,
    "linux": 0.008,
    "windows": 0.016,
    "macos": 0.080,
}

# Approximate monthly baseline assumptions when live run metrics are not supplied.
DEFAULT_RUNS_PER_MONTH = 120
DEFAULT_AVG_JOB_MINUTES = 6.0


class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class RuleId(str, Enum):
    MISSING_DEPENDENCY_CACHE = "missing-dependency-cache"
    MISSING_DOCKER_CACHE = "missing-docker-cache"
    UNFILTERED_TRIGGERS = "unfiltered-triggers"
    MISSING_CONCURRENCY = "missing-concurrency"
    EXPENSIVE_RUNNER_OS = "expensive-runner-os"
    MISSING_TIMEOUT = "missing-timeout"
    REDUNDANT_MATRIX = "redundant-matrix"
    UNPINNED_ACTION = "unpinned-action"


def runner_os_family(runs_on: Any) -> str:
    """Classify a GitHub Actions `runs-on` value into ubuntu, windows, or macos."""
    text = str(runs_on or "").lower()
    if "macos" in text:
        return "macos"
    if "windows" in text:
        return "windows"
    return "ubuntu"


def rate_for_runs_on(runs_on: Any) -> float:
    """Return USD/minute for a given `runs-on` label."""
    return RUNNER_RATES_USD[runner_os_family(runs_on)]


@dataclass
class Finding:
    """A single cost-optimization finding in a workflow file."""

    rule_id: RuleId
    severity: Severity
    workflow_file: str
    job_id: str | None
    title: str
    description: str
    estimated_monthly_minutes_saved: float
    estimated_monthly_dollars_saved: float
    auto_fixable: bool = True
    fix_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["rule_id"] = self.rule_id.value
        data["severity"] = self.severity.value
        return data


@dataclass
class WorkflowSpend:
    """Observed monthly/period spend for a single workflow."""

    workflow_name: str
    workflow_path: str
    total_runs: int
    cancelled_runs: int
    failed_runs: int
    total_minutes: float
    estimated_usd: float
    wasted_superseded_minutes: float = 0.0
    wasted_superseded_usd: float = 0.0
    minutes_by_os: dict[str, float] = field(default_factory=dict)


@dataclass
class ProfileSummary:
    """Aggregated GitHub Actions spend profile from run history."""

    repo: str
    days_analyzed: int
    total_runs: int
    total_minutes: float
    total_estimated_usd: float
    monthly_projected_minutes: float
    monthly_projected_usd: float
    wasted_superseded_usd: float
    workflows: list[WorkflowSpend] = field(default_factory=list)


@dataclass
class RepoReport:
    """Combined static analysis + optional live spend profile report."""

    target: str
    workflows_scanned: int
    findings: list[Finding]
    profile: ProfileSummary | None = None

    @property
    def total_monthly_minutes_saved(self) -> float:
        return round(sum(f.estimated_monthly_minutes_saved for f in self.findings), 1)

    @property
    def total_monthly_dollars_saved(self) -> float:
        return round(sum(f.estimated_monthly_dollars_saved for f in self.findings), 2)

    @property
    def auto_fixable_count(self) -> int:
        return sum(1 for f in self.findings if f.auto_fixable)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "workflows_scanned": self.workflows_scanned,
            "total_findings": len(self.findings),
            "auto_fixable_count": self.auto_fixable_count,
            "estimated_monthly_minutes_saved": self.total_monthly_minutes_saved,
            "estimated_monthly_dollars_saved": self.total_monthly_dollars_saved,
            "findings": [f.to_dict() for f in self.findings],
            "profile": asdict(self.profile) if self.profile else None,
        }
