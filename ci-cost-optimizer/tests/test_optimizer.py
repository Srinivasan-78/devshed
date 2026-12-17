"""Tests for YAML auto-optimizer."""

from __future__ import annotations

from pathlib import Path

import yaml

from ci_cost_optimizer.analyzer import analyze_workflow_file
from ci_cost_optimizer.optimizer import optimize_workflow_file

SAMPLE_WORKFLOW = """
name: CI
on: [push, pull_request]
jobs:
  build:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - run: pytest
"""


def test_optimize_workflow_file_applies_all_fixes_and_is_idempotent(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    wf.write_text(SAMPLE_WORKFLOW, encoding="utf-8")

    diff, changes = optimize_workflow_file(wf, apply=True)
    assert diff
    assert len(changes) >= 5

    # Re-analyzing the optimized file should yield 0 findings
    remaining = analyze_workflow_file(wf, tmp_path)
    assert remaining == []

    # Second run should be a no-op
    diff2, changes2 = optimize_workflow_file(wf, apply=False)
    assert diff2 == ""
    assert changes2 == []

    parsed = yaml.safe_load(wf.read_text(encoding="utf-8"))
    assert parsed["concurrency"]["cancel-in-progress"] is True
    assert parsed["jobs"]["build"]["runs-on"] == "ubuntu-latest"
    assert parsed["jobs"]["build"]["timeout-minutes"] == 20


def test_optimizer_preserves_existing_concurrency_group_and_non_pr_list():
    from ci_cost_optimizer.optimizer import optimize_workflow_dict

    wf = {
        "name": "Custom",
        "on": ["workflow_dispatch", "release"],
        "concurrency": {"group": "my-custom-group"},
        "jobs": {
            "build": {
                "runs-on": "ubuntu-latest",
                "timeout-minutes": 10,
                "steps": [{"run": "echo ok"}],
            }
        },
    }
    optimized, changes = optimize_workflow_dict(wf)
    assert optimized["on"] == ["workflow_dispatch", "release"]
    assert changes == []

    wf_push = {
        "name": "CustomPush",
        "on": {"push": {"paths-ignore": ["**.md"]}},
        "concurrency": {"group": "my-custom-group"},
        "jobs": {
            "build": {
                "runs-on": "ubuntu-latest",
                "timeout-minutes": 10,
                "steps": [{"run": "echo ok"}],
            }
        },
    }
    optimized2, changes2 = optimize_workflow_dict(wf_push)
    assert optimized2["concurrency"] == {"group": "my-custom-group", "cancel-in-progress": True}
    assert len(changes2) == 1


def test_optimizer_handles_null_with_mapping():
    from ci_cost_optimizer.optimizer import optimize_workflow_dict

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
                    {"uses": "docker/build-push-action@v5", "with": None},
                ],
            }
        },
    }
    optimized, changes = optimize_workflow_dict(wf)
    steps = optimized["jobs"]["build"]["steps"]
    assert steps[0]["with"]["cache"] == "pip"
    assert steps[1]["with"]["cache-from"] == "type=gha"
    assert steps[1]["with"]["cache-to"] == "type=gha,mode=max"
    assert len(changes) == 2
