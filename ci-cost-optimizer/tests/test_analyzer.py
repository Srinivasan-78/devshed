"""Tests for static workflow analyzer."""

from __future__ import annotations

from pathlib import Path

from ci_cost_optimizer.analyzer import analyze_repo, analyze_workflow_file
from ci_cost_optimizer.models import RuleId

UNOPTIMIZED_YAML = """
name: Unoptimized CI
on: [push, pull_request]
jobs:
  test:
    runs-on: macos-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "20"
      - uses: docker/build-push-action@v6
        with:
          push: false
      - run: npm test
  windows-lint:
    runs-on: windows-latest
    steps:
      - uses: actions/setup-python@v5
      - run: pytest
  native-ios:
    runs-on: macos-latest
    timeout-minutes: 30
    steps:
      - run: xcodebuild -scheme App test
"""

OPTIMIZED_YAML = """
name: Optimized CI
on:
  push:
    paths-ignore: ["**.md"]
  pull_request:
    paths-ignore: ["**.md"]
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/setup-python@v5
        with:
          cache: pip
      - run: pytest
"""


def test_analyze_detects_all_waste_rules(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    wf.write_text(UNOPTIMIZED_YAML, encoding="utf-8")

    count, findings = analyze_repo(tmp_path)
    assert count == 1

    rules = {f.rule_id for f in findings}
    assert RuleId.MISSING_CONCURRENCY in rules
    assert RuleId.UNFILTERED_TRIGGERS in rules
    assert RuleId.MISSING_DEPENDENCY_CACHE in rules
    assert RuleId.MISSING_DOCKER_CACHE in rules
    assert RuleId.EXPENSIVE_RUNNER_OS in rules
    assert RuleId.MISSING_TIMEOUT in rules

    # native-ios has xcodebuild so it must NOT be flagged for EXPENSIVE_RUNNER_OS
    os_jobs = {f.job_id for f in findings if f.rule_id == RuleId.EXPENSIVE_RUNNER_OS}
    assert os_jobs == {"test", "windows-lint"}


def test_analyze_clean_workflow_returns_zero_findings(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "ci.yml"
    wf.write_text(OPTIMIZED_YAML, encoding="utf-8")

    findings = analyze_workflow_file(wf, tmp_path)
    assert findings == []


def test_analyze_detects_redundant_matrix_waste(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "matrix.yml"
    wf.write_text(
        """
name: Matrix CI
on:
  push:
    paths-ignore: ["**.md"]
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
jobs:
  lint:
    runs-on: ${{ matrix.os }}
    timeout-minutes: 15
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, macos-latest, windows-latest]
    steps:
      - run: ruff check .
  test-no-fail-fast:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    strategy:
      matrix:
        python-version: ["3.11", "3.12"]
    steps:
      - run: pytest
  test-clean-matrix:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    strategy:
      fail-fast: true
      matrix:
        python-version: ["3.11", "3.12"]
    steps:
      - run: pytest
""",
        encoding="utf-8",
    )

    findings = analyze_workflow_file(wf, tmp_path)
    matrix_findings = [f for f in findings if f.rule_id == RuleId.REDUNDANT_MATRIX]
    assert {f.job_id for f in matrix_findings} == {"lint", "test-no-fail-fast"}

    lint_finding = next(f for f in matrix_findings if f.job_id == "lint")
    assert "multi-OS matrix" in lint_finding.description
    assert "fail-fast: false" in lint_finding.description
    assert lint_finding.estimated_monthly_dollars_saved > 0


def test_analyze_detects_unpinned_and_stale_actions(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "actions.yml"
    wf.write_text(
        """
name: Action Pinning
on:
  push:
    paths-ignore: ["**.md"]
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v2
      - uses: actions/setup-node@v2
        with:
          node-version: "20"
          cache: npm
      - uses: some-org/custom-action@v3
      - uses: third-party/tool@main
      - uses: some-org/pinned-action@0123456789abcdef0123456789abcdef01234567
      - uses: actions/checkout@v4
      - uses: ./.github/actions/local
""",
        encoding="utf-8",
    )

    findings = analyze_workflow_file(wf, tmp_path)
    unpinned = [f for f in findings if f.rule_id == RuleId.UNPINNED_ACTION]
    titles = " | ".join(f.title for f in unpinned)
    assert len(unpinned) == 4
    assert "actions/checkout@v2" in titles
    assert "actions/setup-node@v2" in titles
    assert "some-org/custom-action@v3" in titles
    assert "third-party/tool@main" in titles
    assert "pinned-action" not in titles
    assert "actions/checkout@v4" not in titles
    assert "./.github/actions/local" not in titles


def test_cancel_in_progress_string_false_and_expression(tmp_path):
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)

    wf_false = wf_dir / "false_str.yml"
    wf_false.write_text(
        """
name: FalseString
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: ci
  cancel-in-progress: "false"
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ok
""",
        encoding="utf-8",
    )
    findings = analyze_workflow_file(wf_false, tmp_path)
    assert any(f.rule_id == RuleId.MISSING_CONCURRENCY for f in findings)

    wf_expr = wf_dir / "expr.yml"
    wf_expr.write_text(
        """
name: Expr
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: ci
  cancel-in-progress: ${{ !github.event.pull_request.draft }}
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ok
""",
        encoding="utf-8",
    )
    assert analyze_workflow_file(wf_expr, tmp_path) == []


def test_windows_signals_match_choco_exe_and_chocolatey_action(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "win.yml"
    wf.write_text(
        """name: WinChoco
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: g
  cancel-in-progress: true
jobs:
  exe:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - run: choco.exe install foo
  action:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - uses: crazy-max/ghaction-chocolatey@v3
  candy:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - run: echo chocolate
""",
        encoding="utf-8",
    )
    os_jobs = {f.job_id for f in analyze_workflow_file(wf, tmp_path) if f.rule_id == RuleId.EXPENSIVE_RUNNER_OS}
    assert os_jobs == {"candy"}
