"""Tests for GitHub Actions run profiler."""

from __future__ import annotations

from typing import Any

import pytest

from ci_cost_optimizer import profiler
from ci_cost_optimizer.profiler import fetch_github_runs, profile_from_runs_data, validate_repo_slug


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


def test_fetch_github_runs_concurrent_pages_preserves_order(monkeypatch: Any) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    pages_called: list[int] = []

    def fake_fetch_page(
        repo: str,
        since: str,
        page: int,
        token: str | None,
        opener: Any = None,
    ) -> dict[str, Any]:
        pages_called.append(page)
        count = 100 if page < 3 else 25
        return {
            "total_count": 225,
            "workflow_runs": [{"id": page * 1000 + i} for i in range(count)],
        }

    monkeypatch.setattr(profiler, "_fetch_runs_page", fake_fetch_page)
    runs = fetch_github_runs("acme/app", days=30, max_pages=5)
    assert len(runs) == 225
    assert runs[0]["id"] == 1000
    assert runs[100]["id"] == 2000
    assert runs[200]["id"] == 3000
    assert sorted(pages_called) == [1, 2, 3]


def test_fetch_github_runs_stops_early_when_first_page_incomplete(monkeypatch: Any) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    pages_called: list[int] = []

    def fake_fetch_page(
        repo: str,
        since: str,
        page: int,
        token: str | None,
        opener: Any = None,
    ) -> dict[str, Any]:
        pages_called.append(page)
        return {"total_count": 10, "workflow_runs": [{"id": i} for i in range(10)]}

    monkeypatch.setattr(profiler, "_fetch_runs_page", fake_fetch_page)
    runs = fetch_github_runs("acme/app", days=30, max_pages=3)
    assert len(runs) == 10
    assert pages_called == [1]


@pytest.mark.parametrize(
    "bad_repo",
    [
        "",
        "noslash",
        "a/b/c",
        "../etc/passwd",
        "owner/repo?foo=1",
        "owner/..",
        "owner/repo\n",
        "owner/.",
        "./.",
        "../repo",
    ],
)
def test_fetch_github_runs_rejects_invalid_repo_slug(bad_repo):
    with pytest.raises(ValueError, match="invalid repository slug"):
        fetch_github_runs(bad_repo)


def test_validate_repo_slug_accepts_dotted_names():
    assert validate_repo_slug("my.org/repo..v2") == "my.org/repo..v2"


def test_profile_prices_runs_by_local_workflow_runs_on(tmp_path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "mac.yml").write_text(
        "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n  b:\n    runs-on: macos-14\n", encoding="utf-8"
    )
    families = profiler.workflow_runner_families(tmp_path)
    assert families == {".github/workflows/mac.yml": "macos"}

    run = {
        "name": "Mac",
        "path": ".github/workflows/mac.yml@refs/heads/main",
        "conclusion": "success",
        "run_started_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:10:00Z",
    }
    summary = profile_from_runs_data([run], repo="acme/app", workflow_families=families)
    assert summary.workflows[0].minutes_by_os == {"macos": 10.0}
    assert summary.total_estimated_usd == 0.8


def test_fetch_github_runs_warns_when_truncated(monkeypatch: Any, capsys) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(
        profiler,
        "_fetch_runs_page",
        lambda repo, since, page, token, opener=None: {
            "total_count": 500,
            "workflow_runs": [{"id": page * 1000 + i} for i in range(100)],
        },
    )
    runs = fetch_github_runs("acme/app", max_pages=2)
    assert len(runs) == 200
    assert "truncated to 200 of 500" in capsys.readouterr().err
