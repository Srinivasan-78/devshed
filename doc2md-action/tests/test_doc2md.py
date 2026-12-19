import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import convert


def test_output_path_for_disambiguates_multiple_collisions(tmp_path):
    cfg = convert.Config(
        patterns=[],
        output_dir=tmp_path,
        ocr="auto",
        ocr_lang="eng",
        ocr_dpi=200,
        min_chars_per_page=100,
        max_file_bytes=0,
        compact=True,
        merge_into="",
        fail_on_error=False,
    )
    used: set[Path] = set()
    p1 = convert.output_path_for(Path("report.pdf"), cfg, used)
    p2 = convert.output_path_for(Path("report.docx"), cfg, used)
    p3 = convert.output_path_for(Path("report.txt"), cfg, used)
    assert p1.name == "report.md"
    assert p2.name == "report-2.md"
    assert p3.name == "report-3.md"


def test_yaml_quote_escapes_newlines_and_quotes():
    quoted = convert.yaml_quote('a\\b"c\nd\re')
    assert quoted == '"a\\\\b\\"c\\nd\\re"'


def test_compact_markdown_and_strip_repeated_lines():
    pages = ["Header\nBody 1\nFooter", "Header\nBody 2\nFooter", "Header\nBody 3\nFooter"]
    stripped = convert.strip_repeated_lines(pages)
    assert all("Header" not in p and "Footer" not in p for p in stripped)
    assert convert.compact_markdown("a   \n\n\n\nb\n") == "a\n\nb\n"


def test_expand_braces_and_cap():
    assert convert.expand_braces("docs/*.{pdf,docx}") == ["docs/*.pdf", "docs/*.docx"]
    assert convert.expand_braces("{a,b}/{1,2}") == ["a/1", "a/2", "b/1", "b/2"]
    capped = convert.expand_braces("{a,b}" * 12, max_expansions=10)
    assert len(capped) == 10


def test_split_patterns_preserves_braces():
    raw = "docs/**/*.{pdf,docx}, notes/*.md\n\n  slides/*.pptx  "
    assert convert.split_patterns(raw) == [
        "docs/**/*.{pdf,docx}",
        "notes/*.md",
        "slides/*.pptx",
    ]


def test_discover_excludes_dirs_and_resolved_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "keep.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.txt").write_text("no", encoding="utf-8")
    (tmp_path / "markdown").mkdir()
    (tmp_path / "markdown" / "prev.md").write_text("no", encoding="utf-8")
    (tmp_path / "context.md").write_text("merged", encoding="utf-8")

    found = convert.discover(["**/*.txt", "**/*.md", "docs/../node_modules/*.txt"], Path("markdown"), "context.md")
    assert found == [(tmp_path / "docs" / "keep.txt").resolve()]


def test_convert_sheet_preserves_na_and_drops_whitespace_rows(tmp_path):
    csv_path = tmp_path / "data.csv"
    csv_path.write_text("code,empty_col,note\nNA,   ,ok\n   ,  ,   \nN/A, ,done\n", encoding="utf-8")
    cfg = convert.Config(
        patterns=[],
        output_dir=tmp_path / "out",
        ocr="off",
        ocr_lang="eng",
        ocr_dpi=200,
        min_chars_per_page=100,
        max_file_bytes=0,
        compact=True,
        merge_into="",
        fail_on_error=False,
    )
    result = convert.Result(source="data.csv")
    md = convert.convert_sheet(csv_path, cfg, result)
    assert result.pages == 1
    assert "| NA" in md
    assert "| N/A" in md
    assert "empty_col" not in md
    # Only header + separator + 2 non-empty data rows
    table_lines = [line for line in md.splitlines() if line.startswith("|")]
    assert len(table_lines) == 4


def test_compact_markdown_preserves_fenced_code_blocks():
    raw = (
        "Intro   line    here\n\n\n\n"
        "```python\n"
        "x    =    1\n"
        "sep = '--------'\n"
        "```\n\n\n\n"
        "~~~text\n"
        "col1    col2\n"
        "========\n"
        "~~~\n\n\n"
        "Outro   text\n"
    )
    compacted = convert.compact_markdown(raw)
    assert "Intro line here\n\n```python\nx    =    1\nsep = '--------'\n```" in compacted
    assert "~~~text\ncol1    col2\n========\n~~~" in compacted
    assert compacted.endswith("Outro text\n")


def test_write_summary_strips_newlines_and_escapes_pipes(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    results = [
        convert.Result(
            source="dir/a|b`c\nd.txt",
            status="converted",
            kind="text",
            pages=1,
            approx_tokens=10,
        )
    ]
    convert.write_summary(results, 10, 25.0)
    text = summary.read_text(encoding="utf-8")
    assert "`dir/a\\|b\\`c d.txt`" in text


def test_main_reserves_merge_into_and_excludes_empty_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "doc.txt").write_text("hello world", encoding="utf-8")
    (tmp_path / "blank.txt").write_text("   \n  ", encoding="utf-8")
    out_dir = tmp_path / "out"
    merged_file = out_dir / "doc.md"
    summary_file = tmp_path / "summary.md"

    monkeypatch.setenv("INPUT_FILES", "*.txt")
    monkeypatch.setenv("INPUT_OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("INPUT_MERGE_INTO", str(merged_file))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    rc = convert.main()
    assert rc == 0

    # doc.txt would have written to out/doc.md, but merge_into reserved it -> out/doc-2.md
    assert (out_dir / "doc-2.md").exists()
    merged_text = merged_file.read_text(encoding="utf-8")
    assert "hello world" in merged_text
    assert "blank.txt" not in merged_text

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["totals"]["converted"] == 1
    assert manifest["totals"]["empty"] == 1
    assert manifest["totals"]["approx_tokens"] == manifest["files"][1]["approx_tokens"] or manifest["totals"]["approx_tokens"] == sum(
        f["approx_tokens"] for f in manifest["files"] if f["status"] == "converted"
    )


def test_build_llms_txt_and_token_budget_truncation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "alpha.txt").write_text("Alpha summary line.\n\nMore alpha details.", encoding="utf-8")
    (tmp_path / "beta.txt").write_text("Beta summary line.\n\n" + ("word " * 200), encoding="utf-8")
    out_dir = tmp_path / "out"

    monkeypatch.setenv("INPUT_FILES", "*.txt")
    monkeypatch.setenv("INPUT_OUTPUT_DIR", str(out_dir))

    rc = convert.main(["--llms-txt", "--token-budget", "80"])
    assert rc == 0

    llms_txt = (out_dir / "llms.txt").read_text(encoding="utf-8")
    assert "# Docs to Markdown" in llms_txt
    assert "alpha.txt" in llms_txt
    assert "Alpha summary line." in llms_txt
    assert "tokens" in llms_txt

    llms_full = (out_dir / "llms-full.txt").read_text(encoding="utf-8")
    assert convert.approx_tokens(llms_full) <= 80
    assert "truncated to fit token budget" in llms_full


def test_build_llms_full_txt_unlimited_and_env_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "one.txt").write_text("First file content.", encoding="utf-8")
    (tmp_path / "two.txt").write_text("Second file content.", encoding="utf-8")
    out_dir = tmp_path / "out"

    monkeypatch.setenv("INPUT_FILES", "*.txt")
    monkeypatch.setenv("INPUT_OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("INPUT_LLMS_TXT", "true")
    monkeypatch.setenv("INPUT_TOKEN_BUDGET", "0")

    rc = convert.main([])
    assert rc == 0

    llms_txt = (out_dir / "llms.txt").read_text(encoding="utf-8")
    assert "Converted 2 file(s)" in llms_txt
    llms_full = (out_dir / "llms-full.txt").read_text(encoding="utf-8")
    assert "First file content." in llms_full
    assert "Second file content." in llms_full
    assert "truncated to fit token budget" not in llms_full


def test_main_concurrent_conversion_determinism(tmp_path, monkeypatch):
    import time

    monkeypatch.chdir(tmp_path)
    (tmp_path / "alpha.md").write_text("Alpha MD content.", encoding="utf-8")
    (tmp_path / "alpha.txt").write_text("Alpha TXT content.", encoding="utf-8")
    (tmp_path / "beta.txt").write_text("Beta TXT content.", encoding="utf-8")
    (tmp_path / "gamma.txt").write_text("Gamma TXT content.", encoding="utf-8")
    out_dir = tmp_path / "out"
    merged_path = tmp_path / "merged.md"

    orig_convert_file = convert.convert_file
    delays = {"alpha.md": 0.06, "alpha.txt": 0.04, "beta.txt": 0.02, "gamma.txt": 0.0}

    def delayed_convert(path, cfg, result):
        time.sleep(delays.get(path.name, 0.0))
        return orig_convert_file(path, cfg, result)

    monkeypatch.setattr(convert, "convert_file", delayed_convert)
    monkeypatch.setenv("INPUT_FILES", "alpha.md,alpha.txt,beta.txt,gamma.txt")
    monkeypatch.setenv("INPUT_OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("INPUT_MERGE_INTO", str(merged_path))

    rc = convert.main(["--llms-txt"])
    assert rc == 0

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    sources = [entry["source"] for entry in manifest["files"]]
    outputs = [Path(entry["output"]).name for entry in manifest["files"]]
    assert sources == ["alpha.md", "alpha.txt", "beta.txt", "gamma.txt"]
    assert outputs == ["alpha.md", "alpha-2.md", "beta.md", "gamma.md"]

    merged = merged_path.read_text(encoding="utf-8")
    positions = [merged.index(name) for name in ("Alpha MD content.", "Alpha TXT content.", "Beta TXT content.", "Gamma TXT content.")]
    assert positions == sorted(positions)

    llms_txt = (out_dir / "llms.txt").read_text(encoding="utf-8")
    llms_positions = [llms_txt.index(name) for name in ("alpha.md", "alpha.txt", "beta.txt", "gamma.txt")]
    assert llms_positions == sorted(llms_positions)



def test_extract_summary_handles_unclosed_hr():
    doc = "---\nActual summary line after horizontal rule.\n"
    assert convert._extract_summary(doc) == "Actual summary line after horizontal rule."


def test_compact_markdown_empty_returns_empty_string():
    assert convert.compact_markdown("") == ""
    assert convert.compact_markdown("   \n\n\t  \n") == ""


def test_convert_one_missing_file_records_failed_instead_of_crashing(tmp_path):
    cfg = convert.Config(
        patterns=["*.txt"],
        output_dir=tmp_path / "out",
        ocr="off",
        ocr_lang="eng",
        ocr_dpi=200,
        min_chars_per_page=100,
        max_file_bytes=0,
        compact=True,
        merge_into="",
        fail_on_error=False,
    )
    missing = tmp_path / "vanished.txt"
    result, doc = convert._convert_one(missing, cfg)
    assert result.status == "failed"
    assert "FileNotFoundError" in result.error
    assert doc == ""


def test_convert_pdf_stops_ocr_after_total_document_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pymupdf

    pdf = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    for _ in range(5):
        doc.new_page()
    doc.save(pdf)
    doc.close()

    now = [0.0]
    ocr_calls = []

    def fake_ocr(_data, _cfg, _deadline=float("inf"), on_skip=None):
        ocr_calls.append(now[0])
        now[0] += 40.0  # each page burns 40s of the budget
        return f"ocr text {len(ocr_calls)}"

    monkeypatch.setattr(convert, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(convert, "tesseract_available", lambda: True)
    monkeypatch.setattr(convert, "ocr_image_bytes", fake_ocr)
    cfg = convert.Config(
        patterns=[],
        output_dir=tmp_path,
        ocr="always",
        ocr_lang="eng",
        ocr_dpi=72,
        min_chars_per_page=100,
        max_file_bytes=0,
        compact=False,
        merge_into="",
        fail_on_error=False,
        ocr_total_timeout=100,
    )
    result = convert.Result(source=str(pdf))
    body = convert.convert_pdf(pdf, cfg, result)

    assert len(ocr_calls) == 3  # pages 1-3 start before t=100s; pages 4-5 are skipped
    assert "ocr text 3" in body and "## Page 4" not in body
    assert result.warnings == [convert.ocr_budget_warning(cfg)]


def test_load_config_reads_ocr_total_timeout(monkeypatch):
    monkeypatch.setenv("INPUT_OCR_TOTAL_TIMEOUT", "42")
    assert convert.load_config([]).ocr_total_timeout == 42
    monkeypatch.setenv("INPUT_OCR_TOTAL_TIMEOUT", "-5")
    assert convert.load_config([]).ocr_total_timeout == 0
    monkeypatch.delenv("INPUT_OCR_TOTAL_TIMEOUT")
    assert convert.load_config([]).ocr_total_timeout == 600


def test_ocr_budget_warns_only_when_a_frame_is_skipped(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytesseract
    from PIL import Image

    gif = tmp_path / "two.gif"
    frames = [Image.new("L", (8, 8), c) for c in (0, 255)]
    frames[0].save(gif, save_all=True, append_images=frames[1:])

    now = [0.0]

    def fake_tess(_frame, lang=None, timeout=None):
        now[0] += 40.0  # each frame burns 40s
        return f"frame {now[0]}"

    monkeypatch.setattr(convert, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(convert, "tesseract_available", lambda: True)
    monkeypatch.setattr(pytesseract, "image_to_string", fake_tess)

    def run(budget):
        now[0] = 0.0
        cfg = convert.Config(
            patterns=[], output_dir=tmp_path, ocr="always", ocr_lang="eng", ocr_dpi=72,
            min_chars_per_page=100, max_file_bytes=0, compact=False, merge_into="",
            fail_on_error=False, ocr_total_timeout=budget,
        )
        result = convert.Result(source=str(gif))
        convert.convert_image(gif, cfg, result)
        return result.warnings, cfg

    # Budget 50s: frame 1 runs (t=0), frame 2 starts at t=40 < 50 and runs; clock ends at 80 but nothing skipped.
    warnings, _ = run(50)
    assert warnings == []
    # Budget 30s: frame 2 would start at t=40 >= 30, so it is skipped and warned once.
    warnings, cfg = run(30)
    assert warnings == [convert.ocr_budget_warning(cfg)]


def test_approx_tokens_matches_rust_estimate_tokens():
    assert convert.approx_tokens("") == 0
    assert convert.approx_tokens("hi") == 1
    assert convert.approx_tokens("0123456789") == 2  # 2.5 rounds to even
    assert convert.approx_tokens("01234567890123") == 4  # 3.5 rounds to even


def test_discover_skips_symlinks_escaping_the_workspace(tmp_path, monkeypatch, capsys):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("token", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "keep.txt").write_text("ok", encoding="utf-8")
    try:
        (workspace / "leak.txt").symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported here")
    monkeypatch.chdir(workspace)

    found = convert.discover(["*.txt"], Path("markdown"))
    assert found == [(workspace / "keep.txt").resolve()]
    assert "leak.txt" in capsys.readouterr().out

    # An explicitly absolute pattern is the user's choice and may leave the workspace.
    assert convert.discover([str(outside / "*.txt")], Path("markdown")) == [secret.resolve()]


def _cfg(tmp_path, **overrides):
    base = dict(
        patterns=["*"],
        output_dir=tmp_path / "out",
        ocr="off",
        ocr_lang="eng",
        ocr_dpi=200,
        min_chars_per_page=100,
        max_file_bytes=0,
        compact=True,
        merge_into="",
        fail_on_error=False,
    )
    base.update(overrides)
    return convert.Config(**base)


def _forge_declared_size(path, size):
    """Rewrite the central-directory uncompressed size so the zip claims `size` bytes."""
    import struct

    data = bytearray(path.read_bytes())
    cd = data.rfind(b"PK\x01\x02")
    struct.pack_into("<I", data, cd + 24, size)
    path.write_bytes(bytes(data))


def test_zip_bomb_is_skipped_before_conversion(tmp_path, monkeypatch):
    import zipfile

    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w") as archive:
        archive.writestr("word/document.xml", "<w/>")
    _forge_declared_size(bomb, 0xFFFFFFFF)

    def _never(*_a, **_kw):
        raise AssertionError("converter must not run on a bomb")

    monkeypatch.setattr(convert, "convert_file", _never)
    result, doc = convert._convert_one(bomb, _cfg(tmp_path))
    assert result.status == "skipped"
    assert "uncompresses to 4095 MB" in result.error
    assert doc == ""

    many = tmp_path / "many.zip"
    with zipfile.ZipFile(many, "w") as archive:
        for i in range(5):
            archive.writestr(f"f{i}.txt", "x")
    result, _ = convert._convert_one(many, _cfg(tmp_path, max_zip_members=4))
    assert result.status == "skipped" and "5 members" in result.error

    # Limits of 0 disable the check; a non-zip with a zip extension is left to the converter.
    assert convert.zip_limit_error(bomb, _cfg(tmp_path, max_uncompressed_bytes=0)) == ""
    fake = tmp_path / "fake.xlsx"
    fake.write_text("not a zip", encoding="utf-8")
    assert convert.zip_limit_error(fake, _cfg(tmp_path)) == ""


def test_nested_zip_bomb_is_skipped(tmp_path, monkeypatch):
    import io
    import zipfile

    def _never(*_a, **_kw):
        raise AssertionError("converter must not run on a nested archive")

    monkeypatch.setattr(convert, "convert_file", _never)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("big.txt", "x" * 100_000)  # tiny compressed, large once ZipConverter recurses
    for name in ("inner.zip", "inner.bin"):  # caught by extension, then by PK magic alone
        outer = tmp_path / f"outer-{name}.zip"
        with zipfile.ZipFile(outer, "w") as archive:
            archive.writestr("readme.txt", "hello")
            archive.writestr(name, inner.getvalue())
        result, doc = convert._convert_one(outer, _cfg(tmp_path))
        assert result.status == "skipped" and f"nested archive ({name})" in result.error
        assert doc == ""

    # Office files embed other office files legitimately and are not recursed into.
    docx = tmp_path / "embeds.docx"
    with zipfile.ZipFile(docx, "w") as archive:
        archive.writestr("word/document.xml", "<w/>")
        archive.writestr("word/embeddings/sheet.xlsx", inner.getvalue())
    assert convert.zip_limit_error(docx, _cfg(tmp_path)) == ""


def test_oversized_markdown_output_is_skipped(tmp_path, monkeypatch):
    src = tmp_path / "a.txt"
    src.write_text("hi", encoding="utf-8")
    monkeypatch.setattr(convert, "convert_file", lambda *_a: "y" * 2048)
    result, doc = convert._convert_one(src, _cfg(tmp_path, max_uncompressed_bytes=1024))
    assert result.status == "skipped" and "markdown output" in result.error and doc == ""


def test_load_config_reads_zip_limits(monkeypatch):
    monkeypatch.setenv("INPUT_MAX_UNCOMPRESSED_MB", "5")
    monkeypatch.setenv("INPUT_MAX_ZIP_MEMBERS", "7")
    cfg = convert.load_config([])
    assert cfg.max_uncompressed_bytes == 5 * 1024 * 1024
    assert cfg.max_zip_members == 7


def test_nested_zip_behind_junk_prefix_is_skipped(tmp_path):
    import io
    import zipfile

    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("big.txt", "A" * 100_000)
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("x", b"MZ" + b"\0" * 62 + inner.getvalue())  # zipfile still opens this
    assert "nested archive (x)" in convert.zip_limit_error(outer, _cfg(tmp_path))
