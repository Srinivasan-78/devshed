"""Tests for GitHub Actions run profiler."""

from __future__ import annotations

from ci_cost_optimizer.profiler import profile_from_runs_data


def test_profile_from_runs_data_computes_spend_and_cancelled_waste() -> None:
    runs = [
        {
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "run_started_at": "2026-12-01T10:00:00Z",
            "updated_at": "2026-12-01T10:10:00Z",
            "conclusion": "success",
            "runner_os": "ubuntu-latest",
        },
        {
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "run_started_at": "2026-12-01T11:00:00Z",
            "updated_at": "2026-12-01T11:05:00Z",
            "conclusion": "cancelled",
            "runner_os": "macos-latest",
        },
    ]

    summary = profile_from_runs_data(runs, repo="acme/app", days=30)
    assert summary.total_runs == 2
    assert summary.total_minutes == 15.0
    # 10 * 0.008 + 5 * 0.080 = 0.08 + 0.40 = 0.48
    assert summary.total_estimated_usd == 0.48
    assert summary.wasted_superseded_usd == 0.40
    assert len(summary.workflows) == 1
    assert summary.workflows[0].cancelled_runs == 1
