"""CLI entrypoint for ci-cost."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any

from ruamel.yaml import YAMLError

from .analyzer import analyze_repo
from .models import ProfileSummary, RepoReport
from .optimizer import optimize_workflow_file
from .profiler import profile_repo
from .reporter import format_json, format_markdown, format_terminal


def _add_opt_in_flags(p: argparse.ArgumentParser) -> None:
    """Rewrites that can break client workflows; all off by default."""
    p.add_argument(
        "--os-switch",
        action="store_true",
        help="Switch windows/macos jobs to ubuntu-latest (only jobs whose run steps all use shell: bash)",
    )
    p.add_argument(
        "--paths-ignore",
        action="store_true",
        help="Add paths-ignore to unfiltered push/pull_request triggers (can block required checks)",
    )
    p.add_argument(
        "--cancel-in-progress",
        action="store_true",
        help="Cancel superseded runs in pull_request-only workflows with no concurrency set",
    )
    # Kept so existing invocations still parse; OS switching is now off unless --os-switch.
    p.add_argument("--no-os-switch", action="store_true", help=argparse.SUPPRESS)


def _opt_in_kwargs(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    return {
        "include_os_switch": args.os_switch and not args.no_os_switch,
        "include_paths_ignore": args.paths_ignore,
        "include_cancel_in_progress": args.cancel_in_progress,
        "repo_root": root,
    }


def _optimize_each(files: list[Path], root: Path, args: argparse.Namespace, *, apply: bool):
    """Yield `(path, diff, changes)` per file; a file that fails is reported and skipped, not fatal."""
    for wf in files:
        rel = wf.relative_to(root).as_posix()
        try:
            diff, changes = optimize_workflow_file(wf, apply=apply, **_opt_in_kwargs(args, root))
        except (OSError, ValueError, YAMLError) as exc:  # ValueError covers UnicodeDecodeError
            print(f"error: {rel}: {type(exc).__name__}: {exc}", file=sys.stderr)
            yield wf, None, []
            continue
        yield wf, diff, changes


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
    _add_opt_in_flags(p_opt)

    # open-pr
    p_pr = sub.add_parser("open-pr", help="Create a branch, apply optimizations, and open a PR")
    p_pr.add_argument("path", nargs="?", default=".", help="Repository root path")
    p_pr.add_argument("--branch", default="chore/ci-cost-optimize", help="Branch name (default: chore/ci-cost-optimize)")
    p_pr.add_argument("--base", default=None, help="Optional base branch for gh pr create")
    p_pr.add_argument(
        "--title",
        default="chore(ci): optimize GitHub Actions workflows for cost",
        help="Pull request title",
    )
    _add_opt_in_flags(p_pr)
    p_pr.add_argument("--dry-run", action="store_true", help="Preview PR body and actions without calling git/gh")

    return parser


def _render(report: RepoReport, fmt: str) -> str:
    if fmt == "json":
        return format_json(report)
    if fmt == "markdown":
        return format_markdown(report)
    return format_terminal(report)


def _safe_profile_repo(repo: str, days: int, root: Path) -> tuple[ProfileSummary | None, bool]:
    """Fetch live workflow run profile, printing a clean error on failure."""
    try:
        return profile_repo(repo, days=days, repo_root=root), True
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        FileNotFoundError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        err = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        print(f"profile failed: {err}", file=sys.stderr)
        return None, False


def main(argv: list[str] | None = None) -> int:
    # A diff can hold characters (BOM, emoji) the Windows console cannot encode; never crash mid-run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "analyze":
        root = Path(args.path).resolve()
        profile: ProfileSummary | None = None
        if args.repo:
            profile, ok = _safe_profile_repo(args.repo, days=args.days, root=root)
            if not ok:
                return 1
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
        profile, ok = _safe_profile_repo(args.repo, days=args.days, root=root)
        if not ok:
            return 1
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
        total_changes = failures = 0
        for wf, diff, changes in _optimize_each(files, root, args, apply=args.apply):
            failures += diff is None
            if changes:
                total_changes += len(changes)
                action = "APPLIED" if args.apply else "PROPOSED"
                print(f"=== {action}: {wf.relative_to(root).as_posix()} ({len(changes)} changes) ===")
                print(diff)
        if failures:
            print(f"{failures} workflow file(s) could not be optimized", file=sys.stderr)
            return 1
        if total_changes == 0:
            print("All workflows are already optimized.")
        return 0

    if args.command == "open-pr":
        root = Path(args.path).resolve()
        wf_dir = root / ".github" / "workflows"
        if not wf_dir.is_dir():
            print(f"No .github/workflows directory found at {root}", file=sys.stderr)
            return 1

        files = sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml")))
        if not files:
            print(f"No workflow YAML files found in {wf_dir}", file=sys.stderr)
            return 1

        if args.branch.startswith("-"):
            print(f"open-pr failed: invalid branch name {args.branch!r}", file=sys.stderr)
            return 1
        if args.base and args.base.startswith("-"):
            print(f"open-pr failed: invalid base branch {args.base!r}", file=sys.stderr)
            return 1

        count, findings = analyze_repo(root)
        report = RepoReport(
            target=root.name,
            workflows_scanned=count,
            findings=findings,
        )
        pr_body = format_markdown(report)

        if args.dry_run:
            changed_files: list[str] = []
            for wf, _, changes in _optimize_each(files, root, args, apply=False):
                if changes:
                    changed_files.append(wf.relative_to(root).as_posix())
            if not changed_files:
                print("All workflows are already optimized; no PR needed.")
                return 0
            print(f"[dry-run] Would create branch: {args.branch}")
            print(f"[dry-run] Would optimize {len(changed_files)} file(s): {', '.join(changed_files)}")
            print(f"[dry-run] Would commit, push, and run: gh pr create --title {args.title!r}")
            print("\n--- PR Body ---\n")
            print(pr_body)
            return 0

        originals = {wf: wf.read_bytes() for wf in files}
        branch_created = push_started = False
        try:
            # Uncommitted edits to these files would be swept into the PR and lost on rollback.
            dirty = subprocess.run(
                ["git", "status", "--porcelain", "--", *(wf.relative_to(root).as_posix() for wf in files)],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
                timeout=30,
            ).stdout.strip()
            if dirty:
                print("open-pr failed: commit or stash your workflow changes first:\n" + dirty, file=sys.stderr)
                return 1
            subprocess.run(
                ["git", "checkout", "-b", args.branch],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
                timeout=30,
            )
            branch_created = True
            changed_paths: list[str] = []
            for wf, _, changes in _optimize_each(files, root, args, apply=True):
                if changes:
                    changed_paths.append(wf.relative_to(root).as_posix())

            if not changed_paths:
                print("All workflows are already optimized; no PR needed.")
                _rollback_open_pr(root, args.branch, originals)
                return 0

            subprocess.run(
                ["git", "add", *changed_paths],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
                timeout=30,
            )
            subprocess.run(
                ["git", "commit", "-m", args.title, "--", *changed_paths],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
                timeout=30,
            )
            push_started = True
            subprocess.run(
                ["git", "push", "-u", "origin", args.branch],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
                timeout=60,
            )
            gh_cmd = ["gh", "pr", "create", "--title", args.title, "--body", pr_body]
            if args.base:
                gh_cmd.extend(["--base", args.base])
            pr_proc = subprocess.run(
                gh_cmd,
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
                timeout=60,
            )
            print(pr_proc.stdout.strip())
            return 0
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
            err = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
            print(f"open-pr failed: {err}", file=sys.stderr)
            push_failed_cleanly = isinstance(exc, subprocess.CalledProcessError) and exc.cmd[:2] == ["git", "push"]
            if branch_created and (not push_started or push_failed_cleanly):
                _rollback_open_pr(root, args.branch, originals)
            elif push_started:
                # A timed-out push may already have reached the remote: keep the local branch to match it.
                print(f"warning: branch {args.branch!r} may exist on origin; check before re-running", file=sys.stderr)
            return 1

    return 1


def _rollback_open_pr(root: Path, branch: str, originals: dict[Path, bytes]) -> None:
    """Best-effort undo of a failed open-pr: restore workflows, leave and delete the branch."""
    lock = root / ".git" / "index.lock"
    if lock.exists():
        # Never delete it: another git process or IDE may own it.
        print(f"warning: {lock} exists; remove it manually if no git process is running", file=sys.stderr)
    ok = True
    # Workflows were clean at start, so resetting them to HEAD drops only what open-pr staged.
    paths = [wf.relative_to(root).as_posix() for wf in originals]
    for cmd in (["git", "checkout", "-q", "-"], ["git", "reset", "-q", "--", *paths]):
        try:
            subprocess.run(cmd, cwd=root, check=True, text=True, capture_output=True, timeout=30)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
            ok = False
    for wf, data in originals.items():
        wf.write_bytes(data)
    if ok:
        try:
            subprocess.run(["git", "branch", "-D", branch], cwd=root, check=True, text=True, capture_output=True, timeout=30)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
            ok = False
    if not ok:
        print(f"warning: rollback incomplete; check `git status` and branch {branch!r}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
