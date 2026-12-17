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
