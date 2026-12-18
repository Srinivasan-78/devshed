"""Tests for CLI commands and output formats."""

from __future__ import annotations

import json
from pathlib import Path

from ci_cost_optimizer.cli import main


def test_cli_analyze_json_and_fail_on_findings(tmp_path: Path, capsys) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        encoding="utf-8",
    )

    rc = main(["analyze", str(tmp_path), "--format", "json", "--fail-on-findings"])
    assert rc == 1
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["workflows_scanned"] == 1
    assert payload["total_findings"] >= 2
    assert payload["estimated_monthly_dollars_saved"] > 0


def test_cli_optimize_preview_does_not_modify_file(tmp_path: Path, capsys) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    original = "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    wf.write_text(original, encoding="utf-8")

    rc = main(["optimize", str(tmp_path)])
    assert rc == 0
    assert wf.read_text(encoding="utf-8") == original
    assert "PROPOSED:" in capsys.readouterr().out


def test_cli_open_pr_dry_run(tmp_path: Path, capsys) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    original = "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    wf.write_text(original, encoding="utf-8")

    rc = main(["open-pr", str(tmp_path), "--dry-run"])
    assert rc == 0
    assert wf.read_text(encoding="utf-8") == original
    out = capsys.readouterr().out
    assert "[dry-run] Would create branch: chore/ci-cost-optimize" in out
    assert "## CI Cost Profiler & Auto-Optimizer Report" in out


def test_cli_open_pr_dry_run_already_optimized(tmp_path: Path, capsys) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    wf.write_text(
        """name: Optimized
on:
  push:
    paths-ignore: ["**.md"]
concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - run: echo ok
""",
        encoding="utf-8",
    )

    rc = main(["open-pr", str(tmp_path), "--dry-run"])
    assert rc == 0
    assert "already optimized" in capsys.readouterr().out


def test_cli_profile_failure_returns_nonzero(tmp_path: Path, monkeypatch, capsys) -> None:
    import urllib.error

    from ci_cost_optimizer import cli

    def _boom(*args, **kwargs):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(cli, "profile_repo", _boom)

    rc_profile = main(["profile", "owner/repo", "--path", str(tmp_path)])
    assert rc_profile == 1
    assert "profile failed:" in capsys.readouterr().err

    rc_analyze = main(["analyze", str(tmp_path), "--repo", "owner/repo"])
    assert rc_analyze == 1
    assert "profile failed:" in capsys.readouterr().err


def test_cli_open_pr_rejects_dash_branch_and_handles_timeout(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text("on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n", encoding="utf-8")

    rc_bad_branch = main(["open-pr", str(tmp_path), "--branch=--evil"])
    assert rc_bad_branch == 1
    assert "invalid branch name" in capsys.readouterr().err

    rc_bad_base = main(["open-pr", str(tmp_path), "--base=-evil"])
    assert rc_bad_base == 1
    assert "invalid base branch" in capsys.readouterr().err

    def _timeout(*_a, **_kw):
        raise subprocess.TimeoutExpired(cmd=["git", "checkout"], timeout=30)

    monkeypatch.setattr(subprocess, "run", _timeout)
    rc_timeout = main(["open-pr", str(tmp_path), "--branch", "chore/test"])
    assert rc_timeout == 1
    assert "open-pr failed:" in capsys.readouterr().err
