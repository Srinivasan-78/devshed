"""Auto-optimizer: generates safe YAML patches and unified diffs for workflows."""

from __future__ import annotations

import copy
import difflib
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from .analyzer import (
    PR_CONCURRENCY_GROUP,
    _job_has_os_requirement,
    _job_uses_actions_cache,
    get_triggers,
    has_concurrency,
    is_pull_request_only,
)
from .models import runner_os_family

DEFAULT_PATHS_IGNORE = ["**.md", "docs/**", "LICENSE"]

# Dependency trees and VCS internals never hold the project's own manifests.
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "vendor", "site-packages", "__pycache__", ".tox"}
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")


class _TextEdits:
    """Insert-only edits on the original text: untouched bytes (CRLF, BOM, comments, quoting) survive.

    ruamel is used only to locate lines; nothing is re-dumped.
    shortcut: line numbers assume \r/\n breaks only; a raw U+2028/U+0085 in a workflow would shift them.
    """

    def __init__(self, text: str, unit: int) -> None:
        self.lines: list[str] = _LINE_RE.findall(text)
        self.nl = "\r\n" if "\r\n" in text else ("\r" if "\r" in text and "\n" not in text else "\n")
        self.unit = unit
        # (line, 0) belongs to the line above (nested children), (line, 1) to the line below (a new top key).
        self.inserts: dict[tuple[int, int], list[str]] = {}
        self.replacements: dict[int, str] = {}

    def insert(self, line: int, entries: list[tuple[int, str]], *, attach_below: bool = False) -> bool:
        """Insert `(column, text)` lines before line index `line`."""
        self.inserts.setdefault((line, int(attach_below)), []).extend(" " * col + text + self.nl for col, text in entries)
        return True

    def render(self) -> str:
        out: list[str] = []
        for i, line in enumerate([*self.lines, ""]):
            for key in ((i, 0), (i, 1)):
                if key in self.inserts:
                    if out and not out[-1].endswith(("\n", "\r")):
                        out.append(self.nl)  # file ended without a newline
                    out.extend(self.inserts[key])
            out.append(self.replacements.get(i, line))
        return "".join(out)


def _key_pos(node: Any, key: Any) -> list[int] | None:
    """`[key_line, key_col, value_line, value_col]` from ruamel, or None for plain dicts."""
    data = getattr(getattr(node, "lc", None), "data", None)
    return data.get(key) if isinstance(data, dict) else None


def _is_block_map(node: Any) -> bool:
    return isinstance(node, CommentedMap) and not node.fa.flow_style() and bool(node.lc.data)


def _first_key_col(node: Any) -> int:
    return int(min(pos[:2] for pos in node.lc.data.values())[1])


def _insert_first(ed: _TextEdits | None, parent: Any, key: Any, entries: list[tuple[int, str]]) -> bool:
    """Insert entries (depth, text) as the first keys of block mapping `parent[key]`, right below `key:`."""
    if ed is None:
        return True
    child, pos = parent.get(key), _key_pos(parent, key)
    if pos is None:
        return False
    if child is None:
        # `key:` with an empty value: only safe when nothing but a comment follows the colon.
        rest = ed.lines[pos[0]][pos[1]:].split(":", 1)
        if len(rest) != 2 or rest[1].strip()[:1] not in ("", "#"):
            return False
        col, unit = pos[1] + ed.unit, ed.unit
    elif _is_block_map(child) and min(p[0] for p in child.lc.data.values()) > pos[0]:
        col = _first_key_col(child)
        unit = max(col - pos[1], 1)  # this block's own step: files may mix 2 and 4
    else:
        return False
    return ed.insert(pos[0] + 1, [(col + depth * unit, text) for depth, text in entries])


def _single_line_value_end(ed: _TextEdits, node: Any, key: Any) -> int | None:
    """Line index after `key: value` when the scalar value sits on the key's own line, else None."""
    pos = _key_pos(node, key)
    if pos is None or pos[2] != pos[0]:
        return None
    for i in range(pos[0] + 1, len(ed.lines)):
        nxt = ed.lines[i].strip()
        if not nxt:
            continue
        indent = len(ed.lines[i]) - len(ed.lines[i].lstrip(" "))
        return pos[0] + 1 if nxt.startswith("#") or indent <= pos[1] else None  # deeper = continuation
    return pos[0] + 1


def _insert_after(ed: _TextEdits | None, node: Any, key: Any, entries: list[tuple[int, str]]) -> bool:
    """Insert sibling entries (depth, text) right after the single-line `key: value` of block mapping `node`."""
    if ed is None:
        return True
    line = _single_line_value_end(ed, node, key) if _is_block_map(node) else None
    if line is None:
        return False
    col = _key_pos(node, key)[1]  # type: ignore[index]
    return ed.insert(line, [(col + depth * ed.unit, text) for depth, text in entries])


def _add_with_entries(ed: _TextEdits | None, step: Any, entries: list[str]) -> bool:
    """Add keys under the step's `with:` (creating it below `uses:` if absent)."""
    if "with" in step:
        return _insert_first(ed, step, "with", [(0, e) for e in entries])
    return _insert_after(ed, step, "uses", [(0, "with:")] + [(1, e) for e in entries])


def _is_plain_hosted_runner(runs_on: Any) -> bool:
    """True only for a literal GitHub-hosted label; lists, groups, expressions and self-hosted are untouchable."""
    return isinstance(runs_on, str) and "${{" not in runs_on and "self-hosted" not in runs_on.lower()


def _run_steps_portable(job: dict[str, Any], steps: list[Any]) -> bool:
    """A job's `run:` steps survive an OS switch only if each one already runs under bash."""
    defaults = job.get("defaults")
    run_defaults = defaults.get("run") if isinstance(defaults, dict) else None
    job_shell = run_defaults.get("shell") if isinstance(run_defaults, dict) else None
    return all(
        (step.get("shell") or job_shell) == "bash"
        for step in steps
        if isinstance(step, dict) and "run" in step
    )


def _has_file_anywhere(root: Path, names: set[str]) -> bool:
    """Like setup-python's default `**/requirements.txt` / `**/pyproject.toml` lookup."""
    for _dir, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        if names.intersection(files):
            return True
    return False


def _detect_cache_value(uses_base: str, repo_root: Path | None, prior_steps: Sequence[Any] = ()) -> str | None:
    """Return a `cache:` value the setup action can resolve, else None (the step would fail)."""
    if repo_root is None:
        return None

    def has(*globs: str) -> bool:
        return any(next(repo_root.glob(g), None) is not None for g in globs)

    if uses_base == "actions/setup-node":
        found = [v for v, f in (("npm", "package-lock.json"), ("yarn", "yarn.lock"), ("pnpm", "pnpm-lock.yaml")) if has(f)]
        if found == ["pnpm"] and not any(
            isinstance(st, dict) and str(st.get("uses") or "").lower().startswith("pnpm/action-setup")
            for st in prior_steps
        ):
            return None  # setup-node's pnpm cache needs pnpm installed by an earlier step
        return found[0] if len(found) == 1 else None
    if uses_base == "actions/setup-python":
        return "pip" if _has_file_anywhere(repo_root, {"requirements.txt", "pyproject.toml"}) else None
    if uses_base == "actions/setup-java":
        if has("pom.xml"):
            return "maven"
        return "gradle" if has("build.gradle*") else None
    return None


def _insert_key(mapping: dict[str, Any], key: str, value: Any, *, after: str | None = None, before: str | None = None) -> None:
    """Insert near a sibling key so round-tripped YAML reads naturally; falls back to append."""
    keys = list(mapping)
    pos = None
    if after in keys:
        pos = keys.index(after) + 1
    elif before in keys:
        pos = keys.index(before)
    if pos is not None and hasattr(mapping, "insert"):
        mapping.insert(pos, key, value)
    else:
        mapping[key] = value


def _normalize_on_key(data: dict[str, Any]) -> dict[str, Any]:
    """Convert YAML 1.1 `True` key back to string `'on'` before dumping."""
    if True not in data:
        return data  # keeps ruamel CommentedMap (comments, order) intact
    out: dict[str, Any] = {}
    for k, v in data.items():
        key = "on" if k is True else k
        out[key] = v
    return out


def optimize_workflow_dict(
    data: dict[str, Any],
    *,
    include_os_switch: bool = False,
    include_paths_ignore: bool = False,
    include_cancel_in_progress: bool = False,
    repo_root: Path | None = None,
    default_timeout_minutes: int = 20,
    _edits: _TextEdits | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Return an optimized copy of workflow dict and a list of applied change descriptions.

    Risky rewrites are opt-in: OS switching, `paths-ignore` (can deadlock required checks) and
    `cancel-in-progress`. Caches are added only when `repo_root` holds the matching lockfile.
    With `_edits`, a fix is applied only if it can also be written as inserted lines
    (the runs-on value swap of `--os-switch` is the one in-place edit).
    """
    wf = _normalize_on_key(copy.deepcopy(data))
    ed = _edits
    changes: list[str] = []

    triggers = get_triggers(wf)

    # 1. Cancel superseded PR runs (opt-in). Only pull_request-only workflows: each PR number is its own
    # group, so no push/schedule/default-branch run can be cancelled; an existing concurrency is kept.
    if include_cancel_in_progress and is_pull_request_only(triggers) and not has_concurrency(wf) and "jobs" in wf:
        new_conc = {"group": PR_CONCURRENCY_GROUP, "cancel-in-progress": True}
        if _insert_concurrency(ed, wf):
            _insert_key(wf, "concurrency", new_conc, before="jobs")
            changes.append("Added concurrency cancel-in-progress for superseded pull_request runs")

    # 2. Add paths-ignore on unfiltered push / pull_request triggers (opt-in; block-mapping `on:` only,
    # since `on: push` / `on: [push]` cannot gain a filter without rewriting the line)
    raw_on = wf.get("on")
    if include_paths_ignore and isinstance(raw_on, dict) and (ed is None or _is_block_map(raw_on)):
        for trig in ("push", "pull_request"):
            if trig not in raw_on:
                continue
            cfg = raw_on[trig]
            if cfg is not None and not (isinstance(cfg, dict) and "paths" not in cfg and "paths-ignore" not in cfg):
                continue
            entries = [(0, "paths-ignore:")] + [(1, f"- '{p}'") for p in DEFAULT_PATHS_IGNORE]
            if _insert_first(ed, raw_on, trig, entries):
                if cfg is None:
                    raw_on[trig] = {"paths-ignore": list(DEFAULT_PATHS_IGNORE)}
                else:
                    cfg["paths-ignore"] = list(DEFAULT_PATHS_IGNORE)
                changes.append(f"Added paths-ignore filter to on.{trig}")

    # 3. Optimize jobs
    jobs = wf.get("jobs")
    if isinstance(jobs, dict):
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            steps = job.get("steps")
            # A scalar step is invalid YAML for Actions; skip it rather than crash the whole run.
            steps = [st for st in steps if isinstance(st, dict)] if isinstance(steps, list) else []

            runs_on = job.get("runs-on")
            if not _is_plain_hosted_runner(runs_on):
                continue

            # 3a. Switch expensive runner OS to ubuntu-latest if no OS-specific steps (opt-in)
            os_fam = runner_os_family(runs_on)
            if (
                include_os_switch
                and os_fam in ("macos", "windows")
                and not _job_has_os_requirement(steps, os_fam)
                and _run_steps_portable(job, steps)
                and _replace_runs_on(ed, job, runs_on)
            ):
                job["runs-on"] = "ubuntu-latest"
                changes.append(f"Switched jobs.{job_id}.runs-on from {runs_on} to ubuntu-latest")

            # 3b. Dependency & Docker caching
            has_cache = _job_uses_actions_cache(steps)
            # type=gha cache export fails on the docker driver; needs a buildx builder.
            has_buildx = any(
                isinstance(st, dict) and str(st.get("uses") or "").lower().startswith("docker/setup-buildx-action")
                for st in steps
            )
            for idx, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                uses = str(step.get("uses") or "")
                uses_base = uses.split("@", 1)[0].lower()
                with_cfg = step.get("with")
                if not (with_cfg is None or isinstance(with_cfg, dict)):
                    continue
                if getattr(getattr(with_cfg, "anchor", None), "value", None) is not None:
                    continue  # anchored/aliased `with:` is shared; an insert would leak into other steps

                cache_val = None if has_cache else _detect_cache_value(uses_base, repo_root, steps[:idx])
                if cache_val and "cache" not in (with_cfg or {}) and _add_with_entries(ed, step, [f"cache: {cache_val}"]):
                    if step.get("with") is None:
                        step["with"] = {}
                    step["with"]["cache"] = cache_val
                    changes.append(f"Enabled cache: {cache_val} on {uses_base} in {job_id}")

                if (
                    uses_base == "docker/build-push-action"
                    and has_buildx
                    and not {"cache-from", "cache-to"} & set(with_cfg or {})
                    and _add_with_entries(ed, step, ["cache-from: type=gha", "cache-to: type=gha,mode=max"])
                ):
                    if step.get("with") is None:
                        step["with"] = {}
                    step["with"]["cache-from"] = "type=gha"
                    step["with"]["cache-to"] = "type=gha,mode=max"
                    changes.append(f"Enabled GHA Docker layer cache in {job_id}")

            # 3c. Add timeout-minutes if missing: right after a single-line `runs-on:`, so a comment
            # above the next key stays attached to it.
            if "timeout-minutes" not in job and _insert_after(
                ed, job, "runs-on", [(0, f"timeout-minutes: {default_timeout_minutes}")]
            ):
                _insert_key(job, "timeout-minutes", default_timeout_minutes, after="runs-on")
                changes.append(f"Set timeout-minutes: {default_timeout_minutes} on jobs.{job_id}")

    return wf, changes


def _insert_concurrency(ed: _TextEdits | None, wf: Any) -> bool:
    """Insert a top-level concurrency block above `jobs:` and above any comment lines attached to it."""
    if ed is None:
        return True
    pos = _key_pos(wf, "jobs") if _is_block_map(wf) else None
    if pos is None:
        return False
    line = pos[0]
    col = pos[1]
    # Only comments at `jobs:`'s own indent; deeper `#` lines may be block-scalar content.
    while line > 0 and (prev := ed.lines[line - 1]).lstrip().startswith("#") and len(prev) - len(prev.lstrip()) <= col:
        line -= 1
    return ed.insert(
        line,
        [
            (col, "concurrency:"),
            (col + ed.unit, f"group: {PR_CONCURRENCY_GROUP}"),
            (col + ed.unit, "cancel-in-progress: true"),
        ],
        attach_below=True,
    )


def _replace_runs_on(ed: _TextEdits | None, job: Any, runs_on: Any) -> bool:
    """Swap just the runs-on scalar on its line, keeping quotes' absence, comments and line ending."""
    if ed is None:
        return True
    pos = _key_pos(job, "runs-on")
    if pos is None or pos[2] != pos[0] or _single_line_value_end(ed, job, "runs-on") is None:
        return False
    line = ed.lines[pos[0]]
    tok = re.match(r"""'[^']*'|"[^"]*"|[^\s#'"]+""", line[pos[3]:])
    if tok is None or tok.group(0).strip("'\"") != runs_on:
        return False
    ed.replacements[pos[0]] = line[: pos[3]] + "ubuntu-latest" + line[pos[3] + len(tok.group(0)) :]
    return True


def _indent_unit(data: Any) -> int:
    """Indent step of the file, read from `jobs:` to its first job; 2 if unknown."""
    jobs = data.get("jobs") if isinstance(data, dict) else None
    pos = _key_pos(data, "jobs")
    if pos is None or not _is_block_map(jobs):
        return 2
    return max(_first_key_col(jobs) - pos[1], 1)


def optimize_workflow_file(
    path: Path,
    *,
    apply: bool = False,
    include_os_switch: bool = False,
    include_paths_ignore: bool = False,
    include_cancel_in_progress: bool = False,
    repo_root: Path | None = None,
) -> tuple[str, list[str]]:
    """Generate a unified diff for `path`, and optionally write the optimized YAML.

    Only new lines are inserted into the original bytes (newline style and BOM kept);
    `repo_root` defaults to the directory holding `.github/workflows/`.
    """
    raw = path.read_bytes().decode("utf-8")
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    original_text = raw[len(bom) :]
    data = YAML().load(original_text)
    if not isinstance(data, dict):
        return "", []

    edits = _TextEdits(original_text, _indent_unit(data))
    _, changes = optimize_workflow_dict(
        data,
        include_os_switch=include_os_switch,
        include_paths_ignore=include_paths_ignore,
        include_cancel_in_progress=include_cancel_in_progress,
        repo_root=repo_root if repo_root is not None else path.resolve().parent.parent.parent,
        _edits=edits,
    )
    if not changes:
        return "", []

    new_text = edits.render()
    diff = "".join(
        difflib.unified_diff(
            original_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{path.name}",
            tofile=f"b/{path.name}",
        )
    )
    if apply:
        path.write_bytes((bom + new_text).encode("utf-8"))
    return diff, changes
