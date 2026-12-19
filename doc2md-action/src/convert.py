#!/usr/bin/env python3
"""Convert Office documents, PDFs and images into token-efficient Markdown.

Designed to run inside a GitHub Action so that downstream AI agents can be fed
Markdown instead of raw binary documents.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from glob import glob
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
SHEET_EXTS = {".xlsx", ".xlsm", ".csv", ".tsv"}
MARKITDOWN_EXTS = {".docx", ".pptx", ".html", ".htm", ".xml", ".json", ".epub", ".zip"}
TEXT_EXTS = {".txt", ".md", ".markdown", ".rst", ".log"}
LEGACY_OFFICE = {".doc": ".docx", ".ppt": ".pptx", ".xls": ".xlsx"}
# Zip containers whose members are inflated by markitdown/openpyxl; checked for decompression bombs.
ZIP_EXTS = {".zip", ".docx", ".xlsx", ".xlsm", ".pptx", ".epub"}
# markitdown's ZipConverter converts every member, so a member archive escapes the outer size check.
NESTED_ARCHIVE_EXTS = ZIP_EXTS | {".jar", ".odt", ".ods", ".odp", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".tar"}
ARCHIVE_MAGIC = (b"PK\x03\x04", b"\x1f\x8b")

DEFAULT_PATTERN = (
    "**/*.{pdf,docx,doc,xlsx,xlsm,xls,pptx,ppt,png,jpg,jpeg,tif,tiff,bmp,webp,gif,html,htm,xml,json,epub,zip,csv,tsv,txt,md,markdown,rst,log}"
)

# Directories that never contain user documents worth converting.
EXCLUDED_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache"}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    raw = env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name) or default)
    except ValueError:
        return default


@dataclass
class Config:
    patterns: list[str]
    output_dir: Path
    ocr: str
    ocr_lang: str
    ocr_dpi: int
    min_chars_per_page: int
    max_file_bytes: int
    compact: bool
    merge_into: str
    fail_on_error: bool
    llms_txt: bool = False
    token_budget: int = 0
    ocr_total_timeout: int = 600
    max_uncompressed_bytes: int = 200 * 1024 * 1024
    max_zip_members: int = 10000


@dataclass
class Result:
    source: str
    output: str = ""
    status: str = "converted"
    kind: str = ""
    ocr_used: bool = False
    pages: int = 0
    source_bytes: int = 0
    markdown_chars: int = 0
    approx_tokens: int = 0
    error: str = ""
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Input discovery
# ---------------------------------------------------------------------------

MAX_BRACE_EXPANSIONS = 256


def expand_braces(pattern: str, max_expansions: int = MAX_BRACE_EXPANSIONS) -> list[str]:
    """Expand shell style {a,b} alternatives, which glob() does not support."""
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    head, tail = pattern[: match.start()], pattern[match.end() :]
    expanded: list[str] = []
    for option in match.group(1).split(","):
        remaining = max_expansions - len(expanded)
        if remaining <= 0:
            break
        expanded.extend(expand_braces(f"{head}{option}{tail}", remaining))
    return expanded[:max_expansions]


def split_patterns(raw: str) -> list[str]:
    """Split on newlines and commas, but never on a comma inside {a,b}."""
    pieces: list[str] = []
    current: list[str] = []
    depth = 0
    for char in raw:
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        if char == "\n" or (char == "," and depth == 0):
            pieces.append("".join(current))
            current = []
            continue
        current.append(char)
    pieces.append("".join(current))
    return [piece.strip() for piece in pieces if piece.strip()]


def discover(patterns: list[str], output_dir: Path, merge_into: str = "") -> list[Path]:
    # Anything already written by a previous run must not be converted again.
    generated = output_dir.resolve()
    merged = Path(merge_into).resolve() if merge_into else None
    workspace = Path.cwd().resolve()  # the action runs from GITHUB_WORKSPACE
    seen: dict[Path, None] = {}
    for raw in patterns:
        for pattern in expand_braces(raw):
            # Only a pattern that names an outside location may read outside the workspace;
            # otherwise a committed symlink could exfiltrate runner files into the output.
            may_leave = Path(pattern).is_absolute() or ".." in Path(pattern).parts
            for hit in glob(pattern, recursive=True):
                path = Path(hit)
                if not path.is_file():
                    continue
                if EXCLUDED_DIRS.intersection(path.parts):
                    continue
                resolved = path.resolve()
                if EXCLUDED_DIRS.intersection(resolved.parts):
                    continue
                if resolved == generated or generated in resolved.parents or resolved == merged:
                    continue
                if not may_leave and resolved != workspace and workspace not in resolved.parents:
                    print(f"::warning file={escape_property(hit)}::skipped, resolves outside the workspace (symlink?)")
                    continue
                seen.setdefault(resolved, None)
    return sorted(seen)


# ---------------------------------------------------------------------------
# Markdown post-processing
# ---------------------------------------------------------------------------

def strip_repeated_lines(pages: list[str]) -> list[str]:
    """Drop headers and footers that repeat on most pages of a document."""
    if len(pages) < 3:
        return pages

    def edge_lines(page: str, top: bool) -> list[str]:
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        return lines[:2] if top else lines[-2:]

    counts: Counter[str] = Counter()
    for page in pages:
        for line in set(edge_lines(page, True) + edge_lines(page, False)):
            counts[line] += 1

    threshold = max(3, int(len(pages) * 0.6))
    # A page number changes every page, so only constant boilerplate is caught here.
    boilerplate = {
        line
        for line, count in counts.items()
        if count >= threshold and len(line) < 120
    }
    if not boilerplate:
        return pages

    cleaned = []
    for page in pages:
        kept = [line for line in page.splitlines() if line.strip() not in boilerplate]
        cleaned.append("\n".join(kept))
    return cleaned


def _compact_prose(text: str) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Leading indentation is kept: it carries nested-list and code-block structure.
    text = re.sub(r"(?<=\S)[ \t]{2,}", " ", text)
    # Long runs of table padding or underscores carry no information.
    text = re.sub(r"([-_=*])\1{6,}", r"\1\1\1", text)
    return text


def compact_markdown(text: str) -> str:
    """Squeeze whitespace outside fenced code blocks so the same content costs fewer tokens."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    prose_lines: list[str] = []
    fence_char = ""
    fence_len = 0
    had_fence_before = False

    def flush_prose(*, fence_after: bool) -> None:
        if not prose_lines:
            return
        chunk = "\n".join(prose_lines)
        prose_lines.clear()
        if had_fence_before:
            chunk = "\n" + chunk
        if fence_after:
            chunk = chunk + "\n"
        compacted = _compact_prose(chunk)
        if had_fence_before and compacted.startswith("\n"):
            compacted = compacted[1:]
        if fence_after and compacted.endswith("\n"):
            compacted = compacted[:-1]
        out.append(compacted)

    for line in text.split("\n"):
        if not fence_char:
            match = re.match(r"^[ ]{0,3}(`{3,}|~{3,})", line)
            if match:
                fence = match.group(1)
                if fence[0] != "`" or "`" not in line[match.end() :]:
                    flush_prose(fence_after=True)
                    fence_char = fence[0]
                    fence_len = len(fence)
                    out.append(line)
                    continue
            prose_lines.append(line)
        else:
            out.append(line)
            close_match = re.match(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$", line)
            if close_match:
                close_fence = close_match.group(1)
                if close_fence[0] == fence_char and len(close_fence) >= fence_len:
                    fence_char = ""
                    fence_len = 0
                    had_fence_before = True

    flush_prose(fence_after=False)
    body = "\n".join(out).strip()
    return f"{body}\n" if body else ""


def approx_tokens(text: str) -> int:
    """Rough token estimate: about four characters per token for English prose."""
    return max(1, round(len(text) / 4)) if text else 0  # same as Rust estimate_tokens


# ---------------------------------------------------------------------------
# OCR helpers
# ---------------------------------------------------------------------------

_tesseract_checked = False
_tesseract_available = False
_tesseract_lock = threading.Lock()


def tesseract_available() -> bool:
    global _tesseract_checked, _tesseract_available
    with _tesseract_lock:
        if not _tesseract_checked:
            _tesseract_available = shutil.which("tesseract") is not None
            _tesseract_checked = True
        return _tesseract_available


def ocr_deadline(cfg: Config) -> float:
    """Monotonic time after which OCR stops for the current document; 0 disables the cap."""
    return time.monotonic() + cfg.ocr_total_timeout if cfg.ocr_total_timeout > 0 else float("inf")


def ocr_budget_warning(cfg: Config) -> str:
    return f"OCR time budget of {cfg.ocr_total_timeout}s exceeded, remaining pages not OCRed"


def _warn_once(result: Result, warning: str) -> None:
    if warning not in result.warnings:
        result.warnings.append(warning)


def ocr_image_bytes(
    data: bytes, cfg: Config, deadline: float = float("inf"), on_skip: Callable[[], None] | None = None
) -> str:
    import pytesseract
    from PIL import Image, ImageSequence

    texts: list[str] = []
    with Image.open(io.BytesIO(data)) as image:
        # Multi-page TIFFs and animated GIFs carry text on every frame, not just the first.
        for frame in ImageSequence.Iterator(image):
            if time.monotonic() >= deadline:
                if on_skip:
                    on_skip()
                break
            if frame.mode not in {"L", "RGB"}:
                frame = frame.convert("RGB")
            text = pytesseract.image_to_string(frame, lang=cfg.ocr_lang, timeout=60).strip()
            if text and text not in texts:
                texts.append(text)
    return "\n\n".join(texts)


# ---------------------------------------------------------------------------
# Per format converters
# ---------------------------------------------------------------------------

def convert_pdf(path: Path, cfg: Config, result: Result) -> str:
    try:
        import pymupdf as fitz
    except ImportError:  # PyMuPDF older than 1.24.3 only exposes the fitz name
        import fitz

    doc = fitz.open(path)
    try:
        result.pages = doc.page_count
        pages: list[str] = []
        dpi = min(max(cfg.ocr_dpi, 72), 600)
        zoom = dpi / 72.0
        deadline = ocr_deadline(cfg)

        for page in doc:
            text = page.get_text("text").strip()
            needs_ocr = cfg.ocr == "always" or (
                cfg.ocr == "auto" and len(text) < cfg.min_chars_per_page
            )
            if needs_ocr and time.monotonic() >= deadline:
                _warn_once(result, ocr_budget_warning(cfg))
            elif needs_ocr and tesseract_available():
                try:
                    pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
                    ocr_text = ocr_image_bytes(
                        pixmap.tobytes("png"), cfg, deadline, on_skip=lambda: _warn_once(result, ocr_budget_warning(cfg))
                    )
                    # Keep whichever extraction actually produced more content.
                    if len(ocr_text) > len(text):
                        text = ocr_text
                        result.ocr_used = True
                except Exception as exc:  # noqa: BLE001 - keep text layer if OCR fails on a page
                    warning = f"OCR failed on page {page.number + 1}: {type(exc).__name__}: {exc}"
                    if warning not in result.warnings:
                        result.warnings.append(warning)
            elif needs_ocr:
                warning = "tesseract not installed, OCR skipped"
                if warning not in result.warnings:
                    result.warnings.append(warning)
            pages.append(text)
    finally:
        doc.close()

    if cfg.compact:
        pages = strip_repeated_lines(pages)

    body = []
    for index, text in enumerate(pages, start=1):
        if not text.strip():
            continue
        body.append(f"## Page {index}\n\n{text.strip()}")
    return "\n\n".join(body)


def convert_image(path: Path, cfg: Config, result: Result) -> str:
    if cfg.ocr == "off":
        result.warnings.append("ocr disabled, image produced no text")
        return ""
    if not tesseract_available():
        result.warnings.append("tesseract not installed, image produced no text")
        return ""
    deadline = ocr_deadline(cfg)
    # Warn only when a frame was actually skipped, not merely when the clock ran past the deadline.
    text = ocr_image_bytes(path.read_bytes(), cfg, deadline, on_skip=lambda: _warn_once(result, ocr_budget_warning(cfg)))
    result.ocr_used = bool(text)
    return text


def convert_sheet(path: Path, cfg: Config, result: Result) -> str:
    import pandas as pd

    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv"}:
        separator = "\t" if suffix == ".tsv" else ","
        sheets = {
            path.stem: pd.read_csv(path, sep=separator, dtype=str, keep_default_na=False)
        }
    else:
        sheets = pd.read_excel(path, sheet_name=None, dtype=str, keep_default_na=False)

    blocks: list[str] = []
    for name, frame in sheets.items():
        # tabulate does not escape cells, so a "|" or newline would break the table.
        frame = frame.fillna("").map(md_cell)
        non_empty_rows = (frame != "").any(axis=1)
        frame = frame.loc[non_empty_rows]
        non_empty_cols = [
            col for col in frame.columns if any(cell != "" for cell in frame[col])
        ]
        frame = frame[non_empty_cols]
        if frame.empty:
            continue
        frame.columns = [md_cell(str(column)) for column in frame.columns]
        result.pages += 1
        blocks.append(f"## {name}\n\n{frame.to_markdown(index=False)}")
    return "\n\n".join(blocks)


def md_cell(value: str) -> str:
    """Escape one table cell the same way the browser converter does."""
    return re.sub(r"\r\n|\r|\n", " ", value.replace("\\", "\\\\").replace("|", "\\|")).strip()


def convert_with_markitdown(path: Path) -> str:
    from markitdown import MarkItDown

    return MarkItDown(enable_plugins=False).convert(str(path)).text_content or ""


def convert_legacy_office(path: Path, cfg: Config, result: Result) -> str:
    """Upgrade .doc/.xls/.ppt via LibreOffice, then convert the modern file."""
    if not shutil.which("soffice"):
        raise RuntimeError("libreoffice (soffice) is required for legacy Office formats")

    target_ext = LEGACY_OFFICE[path.suffix.lower()]
    with tempfile.TemporaryDirectory() as tmp:
        profile_uri = (Path(tmp) / "profile").as_uri()
        subprocess.run(
            [
                "soffice",
                "--headless",
                f"-env:UserInstallation={profile_uri}",
                "--convert-to",
                target_ext.lstrip("."),
                "--outdir",
                tmp,
                str(path.resolve()),
            ],
            check=True,
            capture_output=True,
            timeout=300,
        )
        converted = Path(tmp) / f"{path.stem}{target_ext}"
        if not converted.exists():
            raise RuntimeError(f"libreoffice did not produce {converted.name}")
        if target_ext == ".xlsx":
            return convert_sheet(converted, cfg, result)
        return convert_with_markitdown(converted)


def zip_limit_error(path: Path, cfg: Config) -> str:
    """Return why a zip-based input would inflate past the limits, or "" if it is within them.

    Uses the sizes declared in the central directory, read before anything is decompressed.
    A non-zip file is left for the converter to reject.
    """
    if path.suffix.lower() not in ZIP_EXTS:
        return ""
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
    except (zipfile.BadZipFile, OSError):
        return ""
    if cfg.max_zip_members and len(members) > cfg.max_zip_members:
        return f"zip has {len(members)} members, more than the {cfg.max_zip_members} limit"
    total = sum(info.file_size for info in members)
    if cfg.max_uncompressed_bytes and total > cfg.max_uncompressed_bytes:
        return (
            f"uncompresses to {total // (1024 * 1024)} MB, more than the "
            f"{cfg.max_uncompressed_bytes // (1024 * 1024)} MB limit"
        )
    # Only .zip recurses (ZipConverter); office/epub embeddings are never converted, so they stay allowed.
    if cfg.max_uncompressed_bytes and path.suffix.lower() == ".zip":
        nested = _nested_archive(path, members)
        if nested:
            return f"contains a nested archive ({nested}), which could inflate past the limits"
    return ""


def _nested_archive(path: Path, members: list[zipfile.ZipInfo]) -> str:
    """Name the first member that is itself an archive, by extension or by its first 4 bytes."""
    with zipfile.ZipFile(path) as archive:
        for info in members:
            if info.is_dir():
                continue
            if Path(info.filename).suffix.lower() in NESTED_ARCHIVE_EXTS:
                return info.filename
            try:
                # zipfile opens a zip with any prefix, so check the whole member, not just its magic bytes.
                with archive.open(info) as member, tempfile.SpooledTemporaryFile(8 << 20) as copy:
                    shutil.copyfileobj(member, copy)
                    copy.seek(0)
                    if copy.read(4).startswith(ARCHIVE_MAGIC) or zipfile.is_zipfile(copy):
                        return info.filename
            except (RuntimeError, NotImplementedError, zipfile.BadZipFile, OSError, EOFError):
                continue  # encrypted/unsupported/corrupt: markitdown cannot read it either
    return ""


def convert_file(path: Path, cfg: Config, result: Result) -> str:
    suffix = path.suffix.lower()
    if suffix in PDF_EXTS:
        result.kind = "pdf"
        return convert_pdf(path, cfg, result)
    if suffix in IMAGE_EXTS:
        result.kind = "image"
        return convert_image(path, cfg, result)
    if suffix in SHEET_EXTS:
        result.kind = "spreadsheet"
        return convert_sheet(path, cfg, result)
    if suffix in LEGACY_OFFICE:
        result.kind = "legacy-office"
        return convert_legacy_office(path, cfg, result)
    if suffix in MARKITDOWN_EXTS:
        result.kind = "document"
        return convert_with_markitdown(path)
    if suffix in TEXT_EXTS:
        result.kind = "text"
        return path.read_text(encoding="utf-8", errors="replace")
    result.kind = "document"
    return convert_with_markitdown(path)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def output_path_for(source: Path, cfg: Config, used: set[Path]) -> Path:
    try:
        relative = source.relative_to(Path.cwd().resolve())
    except ValueError:
        relative = Path(source.name)
    base = cfg.output_dir / relative.with_suffix(".md")
    candidate = base
    # Two inputs may differ only by extension, so disambiguate collisions.
    counter = 2
    while candidate in used:
        candidate = base.with_name(f"{base.stem}-{counter}.md")
        counter += 1
    used.add(candidate)
    return candidate


def yaml_quote(value: str) -> str:
    """Quote a scalar so colons, quotes, newlines and hashes in a path stay valid YAML."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return '"' + escaped + '"'


def front_matter(source: Path, result: Result) -> str:
    return (
        "---\n"
        f"source: {yaml_quote(source.name)}\n"
        f"source_path: {yaml_quote(result.source)}\n"
        f"kind: {yaml_quote(result.kind)}\n"
        f"pages: {result.pages}\n"
        f"ocr: {str(result.ocr_used).lower()}\n"
        "---\n\n"
    )


def _extract_summary(document: str, max_chars: int = 120) -> str:
    """Return the first non-heading prose line of a converted document as a summary."""
    lines = document.replace("\r\n", "\n").split("\n")
    idx = 0
    if lines and lines[0].strip() == "---":
        close_idx = next(
            (i for i in range(1, len(lines)) if lines[i].strip() == "---"),
            None,
        )
        if close_idx is not None:
            idx = close_idx + 1

    for raw_line in lines[idx:]:
        line = raw_line.strip()
        if not line or line.startswith("#") or line == "---":
            continue
        if len(line) > max_chars:
            return line[: max_chars - 3].rstrip() + "..."
        return line
    return ""


TRUNCATION_NOTICE = "\n\n[... truncated to fit token budget ...]"


def build_llms_txt(
    entries: list[tuple[Result, str]],
    output_dir: Path | None = None,
    title: str = "Docs to Markdown",
) -> str:
    """Build an llms.txt index with title, file summaries, and approximate token counts."""
    total_tokens = sum(r.approx_tokens for r, _ in entries)
    lines = [
        f"# {title}",
        "",
        f"> Converted {len(entries)} file(s), ~{total_tokens:,} tokens total.",
        "",
        "## Files",
        "",
    ]
    for result, document in entries:
        rel_path = result.output or result.source
        if output_dir is not None and result.output:
            try:
                rel_path = Path(result.output).relative_to(output_dir).as_posix()
            except ValueError:
                rel_path = Path(result.output).as_posix()
        summary = _extract_summary(document)
        meta = (
            f"~{result.approx_tokens} tokens, {result.kind}"
            if result.kind
            else f"~{result.approx_tokens} tokens"
        )
        if summary:
            lines.append(f"- [{result.source}]({rel_path}) ({meta}): {summary}")
        else:
            lines.append(f"- [{result.source}]({rel_path}) ({meta})")
    return "\n".join(lines) + "\n"


def build_llms_full_txt(documents: list[str], token_budget: int = 0) -> str:
    """Concatenate converted Markdown documents, trimming to token_budget if positive."""
    if not documents:
        return ""
    if token_budget <= 0:
        return "\n\n---\n\n".join(documents)

    max_chars = token_budget * 4
    separator = "\n\n---\n\n"
    parts: list[str] = []
    current_len = 0

    for doc in documents:
        prefix = separator if parts else ""
        needed = len(prefix) + len(doc)
        if current_len + needed <= max_chars:
            parts.append(prefix + doc)
            current_len += needed
            continue

        remaining = max_chars - current_len - len(prefix) - len(TRUNCATION_NOTICE)
        if remaining >= 40:
            snippet = doc[:remaining]
            cut = max(snippet.rfind("\n"), snippet.rfind(" "))
            if cut > remaining // 2:
                snippet = snippet[:cut]
            parts.append(prefix + snippet.rstrip() + TRUNCATION_NOTICE)
        elif not parts:
            budget_chars = max_chars - len(TRUNCATION_NOTICE)
            if budget_chars > 0:
                parts.append(doc[:budget_chars].rstrip() + TRUNCATION_NOTICE)
            else:
                parts.append(doc[:max_chars])
        break

    result = "".join(parts)
    if result and approx_tokens(result) > token_budget:
        result = result[:max_chars]
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--llms-txt", action="store_true", default=None)
    parser.add_argument("--token-budget", type=int, default=None)
    args, _ = parser.parse_known_args(argv)
    return args


def load_config(argv: list[str] | None = None) -> Config:
    args = parse_args(argv)
    raw_patterns = env("INPUT_FILES") or DEFAULT_PATTERN
    patterns = split_patterns(raw_patterns)
    ocr = env("INPUT_OCR", "auto").lower()
    if ocr not in {"auto", "always", "off"}:
        print(f"::warning::unknown ocr mode '{escape_data(ocr)}', falling back to auto")
        ocr = "auto"
    max_mb = env_int("INPUT_MAX_FILE_MB", 100)
    max_unzip_mb = env_int("INPUT_MAX_UNCOMPRESSED_MB", 200)
    llms_txt = args.llms_txt if args.llms_txt is not None else env_bool("INPUT_LLMS_TXT", False)
    token_budget = (
        args.token_budget if args.token_budget is not None else env_int("INPUT_TOKEN_BUDGET", 0)
    )
    return Config(
        patterns=patterns,
        output_dir=Path(env("INPUT_OUTPUT_DIR", "markdown") or "markdown"),
        ocr=ocr,
        ocr_lang=env("INPUT_OCR_LANG", "eng") or "eng",
        ocr_dpi=env_int("INPUT_OCR_DPI", 200),
        min_chars_per_page=env_int("INPUT_MIN_CHARS_PER_PAGE", 100),
        max_file_bytes=max_mb * 1024 * 1024 if max_mb > 0 else 0,
        compact=env_bool("INPUT_COMPACT", True),
        merge_into=env("INPUT_MERGE_INTO"),
        fail_on_error=env_bool("INPUT_FAIL_ON_ERROR", False),
        llms_txt=llms_txt,
        token_budget=max(0, token_budget),
        ocr_total_timeout=max(0, env_int("INPUT_OCR_TOTAL_TIMEOUT", 600)),
        max_uncompressed_bytes=max_unzip_mb * 1024 * 1024 if max_unzip_mb > 0 else 0,
        max_zip_members=max(0, env_int("INPUT_MAX_ZIP_MEMBERS", 10000)),
    )


def escape_data(value: object) -> str:
    """Escape a workflow-command message so newlines cannot cut it short."""
    return str(value).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(value: object) -> str:
    """Escape a workflow-command property such as file=..."""
    return escape_data(value).replace(":", "%3A").replace(",", "%2C")


def write_outputs(values: dict[str, object]) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            # Heredoc syntax keeps a value containing a newline from forging other outputs.
            delimiter = f"ghadelimiter_{uuid.uuid4()}"
            handle.write(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")


def write_summary(results: list[Result], total_tokens: int, saved_pct: float) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return
    converted = [r for r in results if r.status == "converted"]
    lines = [
        "## Docs to Markdown",
        "",
        (
            f"Converted **{len(converted)}** of **{len(results)}** files, "
            f"about **{total_tokens:,}** tokens of Markdown "
            f"({saved_pct:.1f}% smaller than the raw inputs)."
        ),
        "",
        "| Source | Kind | Pages | OCR | Tokens | Status |",
        "| --- | --- | ---: | :-: | ---: | --- |",
    ]
    for r in results:
        safe_src = (
            r.source.replace("|", "\\|")
            .replace("`", "\\`")
            .replace("\r", " ")
            .replace("\n", " ")
        )
        lines.append(
            f"| `{safe_src}` | {r.kind or '-'} | {r.pages or '-'} | "
            f"{'yes' if r.ocr_used else 'no'} | {r.approx_tokens or '-'} | {r.status} |"
        )
    with open(target, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _convert_one(source: Path, cfg: Config) -> tuple[Result, str]:
    try:
        display = os.path.relpath(source, Path.cwd())
    except ValueError:
        display = str(source)
    result = Result(source=display)

    try:
        result.source_bytes = source.stat().st_size
    except OSError as exc:
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}"
        return result, ""

    if cfg.max_file_bytes and result.source_bytes > cfg.max_file_bytes:
        result.status = "skipped"
        result.error = f"larger than {cfg.max_file_bytes // (1024 * 1024)} MB"
        return result, ""

    bomb = zip_limit_error(source, cfg)
    if bomb:
        result.status = "skipped"
        result.error = bomb
        return result, ""

    try:
        markdown = convert_file(source, cfg, result)
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}"
        return result, ""

    if cfg.max_uncompressed_bytes and len(markdown) > cfg.max_uncompressed_bytes:
        result.status = "skipped"
        result.error = f"markdown output is larger than {cfg.max_uncompressed_bytes // (1024 * 1024)} MB"
        return result, ""

    if cfg.compact:
        markdown = compact_markdown(markdown)
    if not markdown.strip():
        result.status = "empty"
        result.error = "no text extracted"

    document = f"{front_matter(source, result)}# {source.name}\n\n{markdown}"
    result.markdown_chars = len(document)
    result.approx_tokens = approx_tokens(document)
    return result, document


def main(argv: list[str] | None = None) -> int:
    cfg = load_config(argv)
    sources = discover(cfg.patterns, cfg.output_dir, cfg.merge_into)
    if not sources:
        print(f"::warning::no input files matched {escape_data(cfg.patterns)}")

    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    results: list[Result] = []
    used_paths: set[Path] = set()
    if cfg.merge_into:
        used_paths.add(Path(cfg.merge_into))
    merged_sections: list[str] = []
    llms_entries: list[tuple[Result, str]] = []

    converted_items: list[tuple[Result, str]] = []
    if sources:
        max_workers = min(len(sources), max(1, os.cpu_count() or 4))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            converted_items = list(executor.map(lambda src: _convert_one(src, cfg), sources))

    for source, (result, document) in zip(sources, converted_items, strict=True):
        file_prop = escape_property(result.source)

        if result.status == "skipped":
            print(f"::warning file={file_prop}::skipped, {result.error}")
            results.append(result)
            continue

        print(f"converting {escape_data(result.source)}")
        if result.status == "failed":
            print(f"::error file={file_prop}::{escape_data(result.error)}")
            results.append(result)
            continue

        if result.status == "empty":
            print(f"::warning file={file_prop}::no text extracted")

        destination = output_path_for(source, cfg, used_paths)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(document, encoding="utf-8")

        result.output = str(destination)
        for warning in result.warnings:
            print(f"::warning file={file_prop}::{escape_data(warning)}")
        results.append(result)
        if result.status == "converted":
            merged_sections.append(document)
            llms_entries.append((result, document))

    manifest_path = cfg.output_dir / "manifest.json"
    total_tokens = sum(r.approx_tokens for r in results if r.status == "converted")
    # Skipped and failed inputs produced no Markdown, so counting their bytes
    # here would report a reduction the action did not actually achieve.
    written = [r for r in results if r.markdown_chars]
    total_source_bytes = sum(r.source_bytes for r in written)
    total_md_chars = sum(r.markdown_chars for r in written)
    saved_pct = (
        max(0.0, (1 - total_md_chars / total_source_bytes) * 100)
        if total_source_bytes
        else 0.0
    )

    manifest_path.write_text(
        json.dumps(
            {
                "files": [asdict(r) for r in results],
                "totals": {
                    "converted": sum(1 for r in results if r.status == "converted"),
                    "failed": sum(1 for r in results if r.status == "failed"),
                    "skipped": sum(1 for r in results if r.status == "skipped"),
                    "empty": sum(1 for r in results if r.status == "empty"),
                    "approx_tokens": total_tokens,
                    "source_bytes": total_source_bytes,
                    "markdown_chars": total_md_chars,
                    "reduction_pct": round(saved_pct, 2),
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    merged_file = ""
    if cfg.merge_into and merged_sections:
        merged_path = Path(cfg.merge_into)
        merged_path.parent.mkdir(parents=True, exist_ok=True)
        merged_path.write_text("\n\n---\n\n".join(merged_sections), encoding="utf-8")
        merged_file = str(merged_path)

    llms_txt_file = ""
    llms_full_txt_file = ""
    if cfg.llms_txt:
        llms_txt_path = cfg.output_dir / "llms.txt"
        llms_full_path = cfg.output_dir / "llms-full.txt"
        llms_txt_path.write_text(
            build_llms_txt(llms_entries, output_dir=cfg.output_dir),
            encoding="utf-8",
        )
        llms_full_path.write_text(
            build_llms_full_txt([doc for _, doc in llms_entries], token_budget=cfg.token_budget),
            encoding="utf-8",
        )
        llms_txt_file = str(llms_txt_path)
        llms_full_txt_file = str(llms_full_path)

    failed = sum(1 for r in results if r.status == "failed")
    converted = sum(1 for r in results if r.status == "converted")

    write_outputs(
        {
            "output-dir": str(cfg.output_dir),
            "files-converted": converted,
            "files-failed": failed,
            "manifest": str(manifest_path),
            "merged-file": merged_file,
            "llms-txt": llms_txt_file,
            "llms-full-txt": llms_full_txt_file,
            "total-tokens": total_tokens,
            "tokens-saved-pct": round(saved_pct, 2),
        }
    )
    write_summary(results, total_tokens, saved_pct)

    print(
        f"done: {converted} converted, {failed} failed, "
        f"~{total_tokens} tokens, {saved_pct:.1f}% smaller than the inputs"
    )
    return 1 if (failed and cfg.fail_on_error) else 0


if __name__ == "__main__":
    sys.exit(main())
