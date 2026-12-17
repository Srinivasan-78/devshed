"""CLI entrypoint for ci-cost."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .analyzer import analyze_repo
from .models import RepoReport
from .optimizer import optimize_workflow_file
from .profiler import profile_repo
from .reporter import format_json, format_markdown, format_terminal


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ci-cost",
        description="GitHub Actions CI Cost Profiler & Auto-Optimizer",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # analyze
    p_analyze = sub.add_parser("analyze", help="Analyze .github/workflows for cost waste")
    p_analyze.add_argument("path", nargs="?", default=".", help="Repository root path")
    p_analyze.add_argument("--repo", help="Optional owner/repo to calibrate savings with live GH Actions runs")
    p_analyze.add_argument("--days", type=int, default=30, help="Days of run history to profile (default: 30)")
    p_analyze.add_argument("--format", choices=("text", "markdown", "json"), default="text")
    p_analyze.add_argument("--fail-on-findings", action="store_true", help="Exit 1 if any findings are detected")

    # profile
    p_profile = sub.add_parser("profile", help="Profile live GitHub Actions spend for owner/repo")
    p_profile.add_argument("repo", help="GitHub repository in owner/repo format")
    p_profile.add_argument("--days", type=int, default=30, help="Days of run history to inspect")
    p_profile.add_argument("--path", default=".", help="Optional local repo path for combined static analysis")
    p_profile.add_argument("--format", choices=("text", "markdown", "json"), default="text")

    # optimize
    p_opt = sub.add_parser("optimize", help="Generate or apply safe YAML cost optimizations")
    p_opt.add_argument("path", nargs="?", default=".", help="Repository root path")
    p_opt.add_argument("--apply", action="store_true", help="Write optimized YAML files in-place")
    p_opt.add_argument("--no-os-switch", action="store_true", help="Do not switch windows/macos jobs to ubuntu-latest")

    return parser


def _render(report: RepoReport, fmt: str) -> str:
    if fmt == "json":
        return format_json(report)
    if fmt == "markdown":
        return format_markdown(report)
    return format_terminal(report)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "analyze":
        root = Path(args.path).resolve()
        profile = profile_repo(args.repo, days=args.days) if args.repo else None
        count, findings = analyze_repo(root, profile=profile)
        report = RepoReport(
            target=args.repo or root.name,
            workflows_scanned=count,
            findings=findings,
            profile=profile,
        )
        print(_render(report, args.format))
        if args.fail_on_findings and findings:
            return 1
        return 0

    if args.command == "profile":
        root = Path(args.path).resolve()
        profile = profile_repo(args.repo, days=args.days)
        count, findings = analyze_repo(root, profile=profile)
        report = RepoReport(
            target=args.repo,
            workflows_scanned=count,
            findings=findings,
            profile=profile,
        )
        print(_render(report, args.format))
        return 0

    if args.command == "optimize":
        root = Path(args.path).resolve()
        wf_dir = root / ".github" / "workflows"
        if not wf_dir.is_dir():
            print(f"No .github/workflows directory found at {root}", file=sys.stderr)
            return 1
        files = sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml")))
        total_changes = 0
        for wf in files:
            diff, changes = optimize_workflow_file(
                wf,
                apply=args.apply,
                include_os_switch=not args.no_os_switch,
            )
            if changes:
                total_changes += len(changes)
                action = "APPLIED" if args.apply else "PROPOSED"
                print(f"=== {action}: {wf.relative_to(root).as_posix()} ({len(changes)} changes) ===")
                print(diff)
        if total_changes == 0:
            print("All workflows are already optimized.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
