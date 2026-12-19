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


def test_cli_open_pr_rolls_back_when_commit_times_out(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    original = "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    wf.write_text(original, encoding="utf-8")
    lock = tmp_path / ".git" / "index.lock"
    calls: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd[:2] == ["git", "commit"]:
            lock.parent.mkdir(exist_ok=True)
            lock.write_text("", encoding="utf-8")  # what a killed git leaves behind
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=30)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    rc = main(["open-pr", str(tmp_path), "--branch", "chore/test"])

    assert rc == 1
    err = capsys.readouterr().err
    assert "open-pr failed:" in err
    assert wf.read_text(encoding="utf-8") == original
    assert lock.exists() and "index.lock exists" in err  # never deleted: may not be ours
    assert ["git", "checkout", "-q", "-"] in calls
    assert ["git", "branch", "-D", "chore/test"] in calls
    assert not any(c[:2] == ["git", "push"] for c in calls)


def test_cli_open_pr_rollback_keeps_preexisting_index_lock(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        encoding="utf-8",
    )
    lock = tmp_path / ".git" / "index.lock"
    lock.parent.mkdir()
    lock.write_text("", encoding="utf-8")

    def _fake_run(cmd, **_kw):
        if cmd[:2] == ["git", "commit"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=30)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert main(["open-pr", str(tmp_path), "--branch", "chore/test"]) == 1
    assert lock.exists()
    assert "index.lock exists" in capsys.readouterr().err


def test_cli_open_pr_keeps_branch_when_push_times_out(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd[:2] == ["git", "push"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=60)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert main(["open-pr", str(tmp_path), "--branch", "chore/test"]) == 1
    assert "may exist on origin" in capsys.readouterr().err
    assert ["git", "branch", "-D", "chore/test"] not in calls


def test_cli_open_pr_rolls_back_when_push_is_rejected(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd[:2] == ["git", "push"]:
            raise subprocess.CalledProcessError(1, cmd, stderr="rejected")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert main(["open-pr", str(tmp_path), "--branch", "chore/test"]) == 1
    assert ["git", "branch", "-D", "chore/test"] in calls


def _git(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", *args], cwd=repo, check=True, text=True, capture_output=True).stdout


def _real_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    wf_dir = repo / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        encoding="utf-8",
    )
    (repo / "notes.txt").write_text("base", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    _git(repo, "remote", "add", "origin", str(tmp_path / "no-such-remote"))
    return repo


def test_cli_open_pr_rollback_keeps_users_unrelated_staged_work(tmp_path: Path, monkeypatch) -> None:
    repo = _real_repo(tmp_path)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    (repo / "notes.txt").write_text("USERWORK", encoding="utf-8")
    _git(repo, "add", "notes.txt")
    wf_before = (repo / ".github" / "workflows" / "ci.yml").read_bytes()

    assert main(["open-pr", str(repo), "--branch", "chore/x"]) == 1  # push to missing remote fails

    assert _git(repo, "branch", "--show-current").strip() == "main"
    assert "chore/x" not in _git(repo, "branch")
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "USERWORK"
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["notes.txt"]
    assert (repo / ".github" / "workflows" / "ci.yml").read_bytes() == wf_before


def test_cli_open_pr_refuses_dirty_workflow_files(tmp_path: Path, capsys) -> None:
    repo = _real_repo(tmp_path)
    wf = repo / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text(encoding="utf-8") + "# local edit\n", encoding="utf-8")

    assert main(["open-pr", str(repo), "--branch", "chore/x"]) == 1
    assert "commit or stash your workflow changes" in capsys.readouterr().err
    assert "chore/x" not in _git(repo, "branch")
