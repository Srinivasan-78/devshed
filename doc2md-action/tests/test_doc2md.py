import json
import sys
from pathlib import Path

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
