"""Tests for YAML auto-optimizer."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ci_cost_optimizer.analyzer import PR_CONCURRENCY_GROUP, analyze_workflow_file
from ci_cost_optimizer.cli import main
from ci_cost_optimizer.optimizer import (
    optimize_workflow_dict,
    optimize_workflow_file,
)

ALL_OPT_IN = {"include_os_switch": True, "include_paths_ignore": True, "include_cancel_in_progress": True}

SAMPLE_WORKFLOW = """
name: CI
on:
  pull_request:
jobs:
  build:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - run: pytest
        shell: bash
"""


def test_optimize_workflow_file_applies_all_fixes_and_is_idempotent(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    wf.write_text(SAMPLE_WORKFLOW, encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")

    diff, changes = optimize_workflow_file(wf, apply=True, **ALL_OPT_IN)
    assert diff
    assert len(changes) >= 5

    # Re-analyzing the optimized file should yield 0 findings
    remaining = analyze_workflow_file(wf, tmp_path)
    assert remaining == []

    # Second run should be a no-op
    diff2, changes2 = optimize_workflow_file(wf, apply=False, **ALL_OPT_IN)
    assert diff2 == ""
    assert changes2 == []

    parsed = yaml.safe_load(wf.read_text(encoding="utf-8"))
    assert parsed["concurrency"] == {"group": PR_CONCURRENCY_GROUP, "cancel-in-progress": True}
    assert parsed["jobs"]["build"]["runs-on"] == "ubuntu-latest"
    assert parsed["jobs"]["build"]["timeout-minutes"] == 20


def _wf(on, **extra):
    return {"on": on, **extra, "jobs": {"b": {"runs-on": "ubuntu-latest", "timeout-minutes": 5, "steps": [{"run": "x"}]}}}


@pytest.mark.parametrize(
    "wf",
    [
        _wf(["workflow_dispatch", "release"]),
        _wf("push"),  # would cancel default-branch runs
        _wf({"pull_request": None, "push": None}),
        _wf({"pull_request_target": None}),  # base-ref context, not the PR
        _wf({"pull_request": None, "schedule": [{"cron": "0 0 * * *"}]}),
        _wf("pull_request", concurrency={"group": "g", "cancel-in-progress": False}),  # explicit choice is kept
        _wf("pull_request", concurrency="g"),
        {"on": "pull_request", "jobs": {"b": {"runs-on": "ubuntu-latest", "timeout-minutes": 5, "concurrency": "j"}}},
    ],
)
def test_cancel_in_progress_only_for_pull_request_only_without_concurrency(wf):
    optimized, changes = optimize_workflow_dict(wf, include_cancel_in_progress=True)
    assert changes == []
    assert optimized == wf


def test_cancel_in_progress_groups_by_pr_number():
    optimized, changes = optimize_workflow_dict(_wf({"pull_request": {"branches": ["main"]}}), include_cancel_in_progress=True)
    assert optimized["concurrency"] == {"group": PR_CONCURRENCY_GROUP, "cancel-in-progress": True}
    assert changes == ["Added concurrency cancel-in-progress for superseded pull_request runs"]


def test_optimizer_handles_null_with_mapping(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    wf = {
        "name": "NullWith",
        "on": {"push": {"paths-ignore": ["**.md"]}},
        "concurrency": {"group": "g", "cancel-in-progress": True},
        "jobs": {
            "build": {
                "runs-on": "ubuntu-latest",
                "timeout-minutes": 10,
                "steps": [
                    {"uses": "actions/setup-python@v5", "with": None},
                    {"uses": "docker/setup-buildx-action@v3"},
                    {"uses": "docker/build-push-action@v5", "with": None},
                ],
            }
        },
    }
    optimized, changes = optimize_workflow_dict(wf, repo_root=tmp_path)
    steps = optimized["jobs"]["build"]["steps"]
    assert steps[0]["with"]["cache"] == "pip"
    assert steps[2]["with"]["cache-from"] == "type=gha"
    assert steps[2]["with"]["cache-to"] == "type=gha,mode=max"
    assert len(changes) == 2

    # Without a buildx builder, type=gha export fails on the docker driver: leave it alone.
    del wf["jobs"]["build"]["steps"][1]
    _, changes = optimize_workflow_dict(wf)
    assert changes == []


def _job(runs_on, *steps, **extra):
    return {"runs-on": runs_on, "steps": list(steps), **extra}


def test_default_optimize_never_touches_triggers_concurrency_or_os():
    wf = {"on": "push", "jobs": {"b": _job("windows-latest", {"run": "echo hi", "shell": "bash"})}}
    optimized, changes = optimize_workflow_dict(wf)
    assert optimized["on"] == "push"
    assert "concurrency" not in optimized
    assert optimized["jobs"]["b"]["runs-on"] == "windows-latest"
    assert changes == ["Set timeout-minutes: 20 on jobs.b"]


@pytest.mark.parametrize(
    "runs_on",
    [
        ["windows-latest", "large"],
        {"group": "win-pool", "labels": ["windows-latest"]},
        "${{ matrix.os }}",
        "self-hosted",
        "[self-hosted, windows]",
    ],
)
def test_never_touches_list_group_expression_or_self_hosted_jobs(runs_on):
    wf = {"on": "push", "jobs": {"b": _job(runs_on, {"uses": "actions/setup-python@v5"})}}
    optimized, changes = optimize_workflow_dict(wf, include_os_switch=True)
    assert optimized["jobs"]["b"] == wf["jobs"]["b"]
    assert changes == []


def test_os_switch_requires_every_run_step_on_bash():
    pwsh = {"on": "push", "jobs": {"b": _job("windows-latest", {"run": "Get-ChildItem"})}}
    _, changes = optimize_workflow_dict(pwsh, include_os_switch=True)
    assert not any("Switched" in c for c in changes)

    bash_default = {
        "on": "push",
        "jobs": {"b": _job("windows-latest", {"run": "ls"}, defaults={"run": {"shell": "bash"}})},
    }
    optimized, _ = optimize_workflow_dict(bash_default, include_os_switch=True)
    assert optimized["jobs"]["b"]["runs-on"] == "ubuntu-latest"


@pytest.mark.parametrize(
    ("action", "files", "expected"),
    [
        ("actions/setup-node@v4", ["package-lock.json"], "npm"),
        ("actions/setup-node@v4", ["yarn.lock"], "yarn"),
        ("actions/setup-node@v4", ["yarn.lock", "package-lock.json"], None),
        ("actions/setup-node@v4", [], None),
        ("actions/setup-python@v5", ["requirements-dev.txt"], None),  # setup-python only globs requirements.txt
        ("actions/setup-python@v5", ["requirements.txt"], "pip"),
        ("actions/setup-python@v5", ["pyproject.toml"], "pip"),
        ("actions/setup-python@v5", ["svc/api/requirements.txt"], "pip"),  # `**/requirements.txt`
        ("actions/setup-python@v5", ["node_modules/x/requirements.txt"], None),
        ("actions/setup-node@v4", ["pnpm-lock.yaml"], None),  # replaced below: no pnpm setup step
        ("actions/setup-python@v5", [], None),
        ("actions/setup-java@v4", ["pom.xml"], "maven"),
        ("actions/setup-java@v4", ["build.gradle.kts"], "gradle"),
        ("actions/setup-java@v4", [], None),
        ("actions/setup-go@v5", ["go.sum"], None),
    ],
)
def test_cache_added_only_when_lockfile_exists(tmp_path: Path, action, files, expected):
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    wf = {"on": "push", "jobs": {"b": _job("ubuntu-latest", {"uses": action}, **{"timeout-minutes": 5})}}
    optimized, changes = optimize_workflow_dict(wf, repo_root=tmp_path)
    step = optimized["jobs"]["b"]["steps"][0]
    if expected is None:
        assert "with" not in step and changes == []
    else:
        assert step["with"]["cache"] == expected


def test_pnpm_cache_needs_pnpm_setup_before_setup_node(tmp_path: Path):
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    node = {"uses": "actions/setup-node@v4"}
    pnpm = {"uses": "pnpm/action-setup@v4"}
    after = {"on": "push", "jobs": {"b": _job("ubuntu-latest", dict(node), dict(pnpm), **{"timeout-minutes": 5})}}
    assert optimize_workflow_dict(after, repo_root=tmp_path)[1] == []
    before = {"on": "push", "jobs": {"b": _job("ubuntu-latest", dict(pnpm), dict(node), **{"timeout-minutes": 5})}}
    optimized, changes = optimize_workflow_dict(before, repo_root=tmp_path)
    assert optimized["jobs"]["b"]["steps"][1]["with"] == {"cache": "pnpm"}
    assert changes == ["Enabled cache: pnpm on actions/setup-node in b"]


COMMENTED_WORKFLOW = """\
# CI for the app -- keep in sync with docs
name: CI
on:
  push:
    branches: [main]  # deploys from here
defaults: &defaults
  run:
    shell: bash
jobs:
  build:
    runs-on: ubuntu-latest  # cheap
    defaults: *defaults
    steps:
      - uses: actions/checkout@v4
      - name: "Quoted name"
        run: echo 'hi'   # say hi

  pinned:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - run: echo done
"""


def test_round_trip_preserves_comments_anchors_and_quotes(tmp_path: Path):
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"

    # No-op: an already-clean file is left byte-identical.
    clean = COMMENTED_WORKFLOW.replace("    runs-on: ubuntu-latest  # cheap\n", "    runs-on: ubuntu-latest  # cheap\n    timeout-minutes: 9\n")
    wf.write_text(clean, encoding="utf-8")
    assert optimize_workflow_file(wf, apply=True) == ("", [])
    assert wf.read_text(encoding="utf-8") == clean

    # Real change: only added lines in the diff; every original line survives verbatim.
    wf.write_text(COMMENTED_WORKFLOW, encoding="utf-8")
    diff, changes = optimize_workflow_file(wf, apply=True)
    assert changes == ["Set timeout-minutes: 20 on jobs.build"]
    removed = [ln for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    assert removed == []
    new_text = wf.read_text(encoding="utf-8")
    assert new_text == COMMENTED_WORKFLOW.replace(
        "    runs-on: ubuntu-latest  # cheap\n", "    runs-on: ubuntu-latest  # cheap\n    timeout-minutes: 20\n"
    )
    assert yaml.safe_load(new_text)["jobs"]["build"]["defaults"] == {"run": {"shell": "bash"}}


def test_cli_still_accepts_no_os_switch(tmp_path: Path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    assert main(["optimize", str(tmp_path), "--no-os-switch"]) == 0


FIDELITY_WORKFLOW = (
    "\ufeff---\r\n"
    "name: fidelity\r\n"
    "on:\r\n"
    "  pull_request:\r\n"
    "    branches: [ main ]\r\n"
    "jobs:\r\n"
    "    build:\r\n"
    "        runs-on: windows-latest\r\n"
    "        # documents steps, must stay attached to it\r\n"
    "        steps:\r\n"
    "          - uses: actions/setup-python@v5\r\n"
    "          - name: folded\r\n"
    "            run: >\r\n"
    "              echo one   \r\n"
    "              echo two\r\n"
    "          - uses: docker/setup-buildx-action@v3\r\n"
    "          - uses: docker/build-push-action@v6\r\n"
    "            with: {push: false}\r\n"
    "  # trailing\r\n"
)


@pytest.mark.parametrize("opt_in", [{}, ALL_OPT_IN])
def test_writer_only_inserts_lines_and_keeps_bytes(tmp_path: Path, opt_in):
    import difflib

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    original = FIDELITY_WORKFLOW.encode("utf-8")
    wf.write_bytes(original)
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")

    _, changes = optimize_workflow_file(wf, apply=True, **opt_in)
    new = wf.read_bytes()
    old_lines, new_lines = original.splitlines(keepends=True), new.splitlines(keepends=True)
    ops = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes()
    assert {tag for tag, *_ in ops} <= {"equal", "insert"}
    added = [ln for tag, _, _, j1, j2 in ops if tag == "insert" for ln in new_lines[j1:j2]]
    assert added and all(ln.endswith(b"\r\n") for ln in added)
    assert new.startswith(b"\xef\xbb\xbf---\r\n")
    # timeout goes right after runs-on, above the comment that documents `steps:`
    assert b"runs-on: windows-latest\r\n        timeout-minutes: 20\r\n        # documents" in new
    assert b"          - uses: actions/setup-python@v5\r\n            with:\r\n                cache: pip\r\n" in new
    assert not any("Docker" in c for c in changes)  # flow-style `with:` cannot gain a line: skipped
    parsed = yaml.safe_load(new.decode("utf-8-sig"))
    assert parsed["jobs"]["build"]["timeout-minutes"] == 20
    if opt_in:
        assert parsed["concurrency"]["cancel-in-progress"] is True
        assert parsed[True]["pull_request"]["paths-ignore"] == ["**.md", "docs/**", "LICENSE"]
    # Idempotent.
    assert optimize_workflow_file(wf, apply=False, **opt_in) == ("", [])


def test_cli_survives_unencodable_output_and_bad_files(tmp_path: Path, monkeypatch, capsys):
    import io
    import sys

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "a_bad.yml").write_bytes(b"\xff\xfe not utf-8")
    (wf_dir / "b_broken.yml").write_text("jobs: [unclosed\n", encoding="utf-8")
    good = wf_dir / "c_good.yml"
    good.write_bytes("\ufeffon: push\njobs:\n  b:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ✓\n".encode())

    console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)
    assert main(["optimize", str(tmp_path), "--apply"]) == 1
    assert b"timeout-minutes: 20" in good.read_bytes()
    console.flush()
    assert b"c_good.yml" in console.buffer.getvalue()
    err = capsys.readouterr().err
    assert "a_bad.yml" in err and "b_broken.yml" in err


def test_round3_writer_edge_cases(tmp_path: Path):
    """Block-scalar `#` lines, explicit empty cache, shared anchors and scalar steps are all left intact."""
    (tmp_path / "requirements.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    wf = tmp_path / "wf.yml"
    text = (
        "on: pull_request\n"
        "env:\n  X: |\n    a\n    # keep me\n"
        "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - just-a-string\n"
        "      - uses: actions/setup-node@v4\n        with:\n          cache: ''\n"
        "      - uses: actions/setup-python@v5\n        with: &w\n          python-version: '3.13'\n"
        "      - uses: actions/setup-node@v4\n        with: *w\n"
    )
    wf.write_text(text, encoding="utf-8")
    optimize_workflow_file(wf, apply=True, repo_root=tmp_path, **ALL_OPT_IN)
    out = yaml.safe_load(wf.read_text(encoding="utf-8"))  # duplicate keys would still parse; check values
    assert out["env"]["X"] == "a\n# keep me\n"
    steps = out["jobs"]["a"]["steps"]
    assert steps[1]["with"]["cache"] == "" and wf.read_text(encoding="utf-8").count("cache:") == 1
    assert "cache" not in steps[2]["with"] and "cache" not in steps[3]["with"]
    assert "concurrency" in out
