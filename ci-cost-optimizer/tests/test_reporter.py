"""Tests for RepoReport annualized savings, category breakdown, and reporters."""

from __future__ import annotations

import json

from ci_cost_optimizer.models import (
    SAVINGS_CATEGORIES,
    Finding,
    RepoReport,
    RuleId,
    Severity,
)
from ci_cost_optimizer.reporter import format_json, format_markdown, format_terminal


def _sample_report() -> RepoReport:
    findings = [
        Finding(
            rule_id=RuleId.MISSING_DEPENDENCY_CACHE,
            severity=Severity.HIGH,
            workflow_file=".github/workflows/ci.yml",
            job_id="build",
            title="Missing npm cache",
            description="Add cache: npm",
            estimated_monthly_minutes_saved=120.0,
            estimated_monthly_dollars_saved=0.96,
        ),
        Finding(
            rule_id=RuleId.EXPENSIVE_RUNNER_OS,
            severity=Severity.HIGH,
            workflow_file=".github/workflows/ci.yml",
            job_id="build",
            title="macOS runner without macOS steps",
            description="Switch to ubuntu-latest",
            estimated_monthly_minutes_saved=0.0,
            estimated_monthly_dollars_saved=51.84,
        ),
        Finding(
            rule_id=RuleId.UNPINNED_ACTION,
            severity=Severity.LOW,
            workflow_file=".github/workflows/ci.yml",
            job_id="build",
            title="Outdated action actions/checkout@v2",
            description="Update to v4",
            estimated_monthly_minutes_saved=15.0,
            estimated_monthly_dollars_saved=0.12,
        ),
    ]
    return RepoReport(target="owner/repo", workflows_scanned=1, findings=findings)


def test_repo_report_annualized_savings_and_category_breakdown() -> None:
    report = _sample_report()

    assert report.total_monthly_minutes_saved == 135.0
    assert report.total_monthly_dollars_saved == 52.92
    assert report.total_annual_hours_saved == 27.0
    assert report.total_annual_dollars_saved == 635.04
    assert report.total_annual_co2_kg_saved == 0.65

    breakdown = report.savings_by_category
    assert set(breakdown.keys()) == set(SAVINGS_CATEGORIES)
    assert breakdown["caching"]["findings_count"] == 1
    assert breakdown["caching"]["annual_hours_saved"] == 24.0
    assert breakdown["caching"]["annual_dollars_saved"] == 11.52
    assert breakdown["runner_os"]["findings_count"] == 1
    assert breakdown["runner_os"]["annual_dollars_saved"] == 622.08
    assert breakdown["security"]["findings_count"] == 1
    assert breakdown["matrix"]["findings_count"] == 0


def test_reporters_include_annualized_savings_and_categories() -> None:
    report = _sample_report()

    payload = json.loads(format_json(report))
    assert payload["estimated_annual_hours_saved"] == 27.0
    assert payload["estimated_annual_dollars_saved"] == 635.04
    assert payload["total_annual_co2_kg_saved"] == 0.65
    assert payload["savings_by_category"]["caching"]["findings_count"] == 1

    md = format_markdown(report)
    assert "Estimated annual savings:" in md
    assert "~$635.04/yr" in md
    assert "~0.65 kg CO2/yr" in md
    assert "### Savings Breakdown by Category" in md
    assert "| `runner_os` |" in md

    term = format_terminal(report)
    assert "hours/yr" in term
    assert "~$635.04/yr" in term
    assert "~0.65 kg CO2/yr" in term
    assert "Savings breakdown by category:" in term
