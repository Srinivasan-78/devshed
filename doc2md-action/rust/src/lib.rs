//! Core Markdown compaction, CSV/HTML conversion, and `llms.txt` generation utilities.

use regex::{Captures, Regex};
use serde::{Deserialize, Serialize};
use std::sync::OnceLock;

/// Python's `str.strip()` treats U+001C..U+001F as whitespace; Rust's `trim()` does not.
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

trait PyStrip {
    fn py_trim(&self) -> &str;
    fn py_trim_end(&self) -> &str;
}

impl PyStrip for str {
    fn py_trim(&self) -> &str {
        self.trim_matches(is_py_space)
    }
    fn py_trim_end(&self) -> &str {
        self.trim_end_matches(is_py_space)
    }
}

/// Notice appended when `build_llms_full_txt` truncates content to fit a token budget.
pub const TRUNCATION_NOTICE: &str = "\n\n[... truncated to fit token budget ...]";

/// A converted document entry used to build `llms.txt` and `llms-full.txt`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DocEntry {
    /// Original source file path or name.
    pub source: String,
    /// Output Markdown file path (falls back to `source` when empty).
    #[serde(default)]
    pub output: String,
    /// Document kind label (e.g., `"pdf"`, `"csv"`, `"html"`).
    #[serde(default)]
    pub kind: String,
    /// Converted Markdown content.
    pub content: String,
}

/// Estimate the token count of `text` using ~4 characters per token.
pub fn estimate_tokens(text: &str) -> usize {
    if text.is_empty() {
        return 0;
    }
    // round_ties_even matches Python's banker's rounding in `approx_tokens`.
    ((text.chars().count() as f64) / 4.0)
        .round_ties_even()
        .max(1.0) as usize
}

/// Expand shell-style `{a,b}` brace alternatives up to `max_expansions` results.
///
/// Prevents exponential blowup on patterns with many nested or repeated brace groups.
pub fn expand_braces(pattern: &str, max_expansions: usize) -> Vec<String> {
    if max_expansions == 0 {
        return Vec::new();
    }

    static BRACE_RE: OnceLock<Regex> = OnceLock::new();
    let re = BRACE_RE.get_or_init(|| Regex::new(r"\{([^{}]*)\}").expect("valid brace regex"));

    let Some(caps) = re.captures(pattern) else {
        return vec![pattern.to_string()];
    };
    let full = caps.get(0).expect("group 0 always exists");
    let inner = caps.get(1).expect("group 1 always exists").as_str();
    let head = &pattern[..full.start()];
    let tail = &pattern[full.end()..];

    let mut expanded = Vec::new();
    for option in inner.split(',') {
        let remaining = max_expansions.saturating_sub(expanded.len());
        if remaining == 0 {
            break;
        }
        let candidate = format!("{head}{option}{tail}");
        expanded.extend(expand_braces(&candidate, remaining));
    }
    expanded.truncate(max_expansions);
    expanded
}

/// Collapse runs of 7 or more identical separator characters (`-`, `_`, `=`, `*`) to 3.
fn collapse_separator_runs(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if matches!(ch, '-' | '_' | '=' | '*') {
            let mut count = 1usize;
            while chars.peek() == Some(&ch) {
                chars.next();
                count += 1;
            }
            let emit = if count >= 7 { 3 } else { count };
            for _ in 0..emit {
                out.push(ch);
            }
        } else {
            out.push(ch);
        }
    }
    out
}

/// Compact prose outside fenced code blocks: strip trailing spaces, collapse
/// excessive blank lines, and normalize inline whitespace runs.
fn compact_prose(text: &str) -> String {
    static TRAILING_WS_RE: OnceLock<Regex> = OnceLock::new();
    static MULTI_NL_RE: OnceLock<Regex> = OnceLock::new();
    static INLINE_WS_RE: OnceLock<Regex> = OnceLock::new();

    let trailing_ws =
        TRAILING_WS_RE.get_or_init(|| Regex::new(r"[ \t]+\n").expect("valid trailing ws regex"));
    let multi_nl = MULTI_NL_RE.get_or_init(|| Regex::new(r"\n{3,}").expect("valid multi nl regex"));
    let inline_ws = INLINE_WS_RE
        .get_or_init(|| Regex::new(r"([^\s\x1c-\x1f])[ \t]{2,}").expect("valid inline ws regex"));

    let s = trailing_ws.replace_all(text, "\n");
    let s = multi_nl.replace_all(&s, "\n\n");
    let s = inline_ws.replace_all(&s, "$1 ");
    collapse_separator_runs(&s)
}

/// Compact Markdown by collapsing excessive blank lines and trailing spaces while
/// preserving fenced code blocks (```` ``` ```` and `~~~`) verbatim.
pub fn compact_markdown(text: &str) -> String {
    static OPEN_FENCE_RE: OnceLock<Regex> = OnceLock::new();
    static CLOSE_FENCE_RE: OnceLock<Regex> = OnceLock::new();

    let open_fence_re = OPEN_FENCE_RE
        .get_or_init(|| Regex::new(r"^[ ]{0,3}(`{3,}|~{3,})").expect("valid open fence regex"));
    let close_fence_re = CLOSE_FENCE_RE.get_or_init(|| {
        Regex::new(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$").expect("valid close fence regex")
    });

    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let mut out: Vec<String> = Vec::new();
    let mut prose_lines: Vec<String> = Vec::new();
    let mut fence_char: Option<char> = None;
    let mut fence_len: usize = 0;
    let mut had_fence_before = false;

    let flush_prose = |prose_lines: &mut Vec<String>,
                       out: &mut Vec<String>,
                       had_fence_before: bool,
                       fence_after: bool| {
        if prose_lines.is_empty() {
            return;
        }
        let mut chunk = prose_lines.join("\n");
        prose_lines.clear();
        if had_fence_before {
            chunk.insert(0, '\n');
        }
        if fence_after {
            chunk.push('\n');
        }
        let mut compacted = compact_prose(&chunk);
        if had_fence_before && compacted.starts_with('\n') {
            compacted.remove(0);
        }
        if fence_after && compacted.ends_with('\n') {
            compacted.pop();
        }
        out.push(compacted);
    };

    for line in normalized.split('\n') {
        if let Some(f_char) = fence_char {
            out.push(line.to_string());
            if let Some(caps) = close_fence_re.captures(line) {
                let close_fence = caps.get(1).expect("group 1").as_str();
                if close_fence.starts_with(f_char) && close_fence.len() >= fence_len {
                    fence_char = None;
                    fence_len = 0;
                    had_fence_before = true;
                }
            }
        } else {
            if let Some(caps) = open_fence_re.captures(line) {
                let fence_match = caps.get(1).expect("group 1");
                let fence = fence_match.as_str();
                let first = fence.chars().next().expect("non-empty fence");
                let rest = &line[fence_match.end()..];
                if first != '`' || !rest.contains('`') {
                    flush_prose(&mut prose_lines, &mut out, had_fence_before, true);
                    fence_char = Some(first);
                    fence_len = fence.len();
                    out.push(line.to_string());
                    continue;
                }
            }
            prose_lines.push(line.to_string());
        }
    }

    flush_prose(&mut prose_lines, &mut out, had_fence_before, false);
    let joined = out.join("\n");
    let trimmed = joined.py_trim();
    if trimmed.is_empty() {
        String::new()
    } else {
        format!("{trimmed}\n")
    }
}

/// Escape one Markdown table cell: backslashes, pipes, and embedded newlines.
fn md_cell(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('|', "\\|")
        .replace("\r\n", " ")
        .replace(['\r', '\n'], " ")
        .py_trim()
        .to_string()
}

/// Parse RFC-4180 CSV text into rows of raw cell strings.
fn parse_csv_rows(csv_text: &str) -> Vec<Vec<String>> {
    let normalized = csv_text.replace("\r\n", "\n").replace('\r', "\n");
    let mut rows: Vec<Vec<String>> = Vec::new();
    let mut current_row: Vec<String> = Vec::new();
    let mut current_cell = String::new();
    let mut in_quotes = false;
    let mut chars = normalized.chars().peekable();

    while let Some(ch) = chars.next() {
        if in_quotes {
            if ch == '"' {
                if chars.peek() == Some(&'"') {
                    chars.next();
                    current_cell.push('"');
                } else {
                    in_quotes = false;
                }
            } else {
                current_cell.push(ch);
            }
        } else {
            match ch {
                '"' if current_cell.is_empty() => {
                    in_quotes = true;
                }
                ',' => {
                    current_row.push(std::mem::take(&mut current_cell));
                }
                '\n' => {
                    current_row.push(std::mem::take(&mut current_cell));
                    rows.push(std::mem::take(&mut current_row));
                }
                _ => current_cell.push(ch),
            }
        }
    }

    if !current_cell.is_empty() || !current_row.is_empty() {
        current_row.push(current_cell);
        rows.push(current_row);
    }

    rows
}

/// Convert CSV text into a Markdown table, preserving literal `"NA"`, `"N/A"`,
/// `"null"`, and `"None"`, dropping whitespace-only rows, and escaping `|` in cells.
pub fn csv_to_markdown(csv_text: &str, title: &str) -> String {
    let raw_rows = parse_csv_rows(csv_text);
    let mut escaped_rows: Vec<Vec<String>> = raw_rows
        .into_iter()
        .map(|row| {
            row.into_iter()
                .map(|cell| md_cell(&cell))
                .collect::<Vec<_>>()
        })
        .filter(|row| row.iter().any(|cell| !cell.is_empty()))
        .collect();

    if escaped_rows.is_empty() {
        return String::new();
    }

    let col_count = escaped_rows.iter().map(Vec::len).max().unwrap_or(0);
    if col_count == 0 {
        return String::new();
    }

    for row in &mut escaped_rows {
        row.resize(col_count, String::new());
    }

    let header = &escaped_rows[0];
    let data_rows = &escaped_rows[1..];

    let mut lines = Vec::with_capacity(data_rows.len() + 4);
    if !title.py_trim().is_empty() {
        lines.push(format!("## {}", title.py_trim()));
        lines.push(String::new());
    }

    lines.push(format!("| {} |", header.join(" | ")));
    let separators = vec!["---"; col_count].join(" | ");
    lines.push(format!("| {separators} |"));
    for row in data_rows {
        lines.push(format!("| {} |", row.join(" | ")));
    }

    format!("{}\n", lines.join("\n"))
}

/// Decode common named and numeric HTML entities.
fn decode_html_entities(text: &str) -> String {
    static NUM_ENTITY_RE: OnceLock<Regex> = OnceLock::new();
    let num_re = NUM_ENTITY_RE
        .get_or_init(|| Regex::new(r"&#(x[0-9A-Fa-f]+|[0-9]+);").expect("valid entity regex"));

    let decoded_num = num_re.replace_all(text, |caps: &Captures<'_>| {
        let raw = caps.get(1).expect("group 1").as_str();
        let code = if let Some(hex) = raw.strip_prefix(['x', 'X']) {
            u32::from_str_radix(hex, 16).ok()
        } else {
            raw.parse::<u32>().ok()
        };
        code.and_then(char::from_u32)
            .map_or_else(|| caps[0].to_string(), |c| c.to_string())
    });

    decoded_num
        .replace("&nbsp;", " ")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
}

/// Convert lightweight HTML to clean Markdown (headings, links, lists, inline
/// emphasis/code, preformatted blocks, and tag stripping).
pub fn html_to_markdown(html: &str) -> String {
    static COMMENT_RE: OnceLock<Regex> = OnceLock::new();
    static SCRIPT_RE: OnceLock<Regex> = OnceLock::new();
    static STYLE_RE: OnceLock<Regex> = OnceLock::new();
    static PRE_CODE_RE: OnceLock<Regex> = OnceLock::new();
    static HEADING_RE: OnceLock<Regex> = OnceLock::new();
    static LINK_RE: OnceLock<Regex> = OnceLock::new();
    static STRONG_RE: OnceLock<Regex> = OnceLock::new();
    static EM_RE: OnceLock<Regex> = OnceLock::new();
    static CODE_RE: OnceLock<Regex> = OnceLock::new();
    static LI_OPEN_RE: OnceLock<Regex> = OnceLock::new();
    static BR_RE: OnceLock<Regex> = OnceLock::new();
    static BLOCK_CLOSE_RE: OnceLock<Regex> = OnceLock::new();
    static TAG_RE: OnceLock<Regex> = OnceLock::new();

    let comment_re =
        COMMENT_RE.get_or_init(|| Regex::new(r"(?s)<!--.*?-->").expect("valid comment regex"));
    let script_re = SCRIPT_RE.get_or_init(|| {
        Regex::new(r"(?is)<script\b[^>]*>.*?</script>").expect("valid script regex")
    });
    let style_re = STYLE_RE
        .get_or_init(|| Regex::new(r"(?is)<style\b[^>]*>.*?</style>").expect("valid style regex"));
    let pre_code_re = PRE_CODE_RE.get_or_init(|| {
        Regex::new(r"(?is)<pre\b[^>]*>(?:\s*<code\b[^>]*>)?(.*?)(?:</code>\s*)?</pre>")
            .expect("valid pre regex")
    });
    let heading_re = HEADING_RE.get_or_init(|| {
        Regex::new(r"(?is)<h([1-6])\b[^>]*>(.*?)</h[1-6]>").expect("valid heading regex")
    });
    let link_re = LINK_RE.get_or_init(|| {
        Regex::new(r#"(?is)<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|'([^']*)')[^>]*>(.*?)</a>"#)
            .expect("valid link regex")
    });
    let strong_re = STRONG_RE.get_or_init(|| {
        Regex::new(r"(?is)<(?:strong|b)\b[^>]*>(.*?)</(?:strong|b)>").expect("valid strong regex")
    });
    let em_re = EM_RE.get_or_init(|| {
        Regex::new(r"(?is)<(?:em|i)\b[^>]*>(.*?)</(?:em|i)>").expect("valid em regex")
    });
    let code_re = CODE_RE
        .get_or_init(|| Regex::new(r"(?is)<code\b[^>]*>(.*?)</code>").expect("valid code regex"));
    let li_open_re =
        LI_OPEN_RE.get_or_init(|| Regex::new(r"(?is)<li\b[^>]*>").expect("valid li regex"));
    let br_re = BR_RE.get_or_init(|| Regex::new(r"(?is)<br\s*/?>").expect("valid br regex"));
    let block_close_re = BLOCK_CLOSE_RE.get_or_init(|| {
        Regex::new(r"(?is)</(?:p|div|li|ul|ol|blockquote|tr|section|article|header|footer)>")
            .expect("valid block close regex")
    });
    let tag_re = TAG_RE.get_or_init(|| Regex::new(r"(?s)<[^>]+>").expect("valid tag regex"));

    let s = comment_re.replace_all(html, "");
    let s = script_re.replace_all(&s, "");
    let s = style_re.replace_all(&s, "");

    let mut pre_blocks: Vec<String> = Vec::new();
    let s = pre_code_re.replace_all(&s, |caps: &Captures<'_>| {
        let inner = tag_re.replace_all(&caps[1], "");
        let decoded = decode_html_entities(inner.trim_matches('\n'));
        let idx = pre_blocks.len();
        pre_blocks.push(format!("\n\n```\n{decoded}\n```\n\n"));
        format!("\x00DOC2MD_PRE_{idx}\x00")
    });

    let s = heading_re.replace_all(&s, |caps: &Captures<'_>| {
        let level: usize = caps[1].parse().unwrap_or(1);
        let hashes = "#".repeat(level);
        let inner = tag_re.replace_all(&caps[2], "");
        let clean = inner.split_whitespace().collect::<Vec<_>>().join(" ");
        format!("\n\n{hashes} {clean}\n\n")
    });

    let s = link_re.replace_all(&s, |caps: &Captures<'_>| {
        let href = caps
            .get(1)
            .or_else(|| caps.get(2))
            .map_or("", |m| m.as_str())
            .py_trim();
        let text = tag_re.replace_all(&caps[3], "");
        let clean_text = text.split_whitespace().collect::<Vec<_>>().join(" ");
        format!("[{clean_text}]({href})")
    });

    let s = strong_re.replace_all(&s, "**$1**");
    let s = em_re.replace_all(&s, "*$1*");
    let s = code_re.replace_all(&s, "`$1`");
    let s = li_open_re.replace_all(&s, "\n- ");
    let s = br_re.replace_all(&s, "\n");
    let s = block_close_re.replace_all(&s, "\n\n");
    let s = tag_re.replace_all(&s, "");
    let mut s = decode_html_entities(&s);
    for (idx, block) in pre_blocks.into_iter().enumerate() {
        let token = format!("\x00DOC2MD_PRE_{idx}\x00");
        s = s.replace(&token, &block);
    }

    compact_markdown(&s)
}

/// Extract the first non-heading, non-frontmatter prose line as a short summary.
fn extract_summary(document: &str, max_chars: usize) -> String {
    let normalized = document.replace("\r\n", "\n");
    let lines: Vec<&str> = normalized.split('\n').collect();
    let mut idx = 0;
    if lines.first().is_some_and(|l| l.py_trim() == "---") {
        if let Some(close_rel) = lines[1..].iter().position(|l| l.py_trim() == "---") {
            idx = close_rel + 2;
        }
    }

    for raw_line in lines.get(idx..).unwrap_or(&[]) {
        let line = raw_line.py_trim();
        if line.is_empty() || line.starts_with('#') || line == "---" {
            continue;
        }
        if line.chars().count() > max_chars {
            let cut: String = line.chars().take(max_chars.saturating_sub(3)).collect();
            return format!("{}...", cut.py_trim_end());
        }
        return line.to_string();
    }
    String::new()
}

/// Build an `llms.txt` index with file summaries and approximate token counts.
pub fn build_llms_txt(entries: &[DocEntry]) -> String {
    let total_tokens: usize = entries.iter().map(|e| estimate_tokens(&e.content)).sum();
    let mut lines = vec![
        "# Docs to Markdown".to_string(),
        String::new(),
        format!(
            "> Converted {} file(s), ~{total_tokens} tokens total.",
            entries.len()
        ),
        String::new(),
        "## Files".to_string(),
        String::new(),
    ];

    for entry in entries {
        let rel_path = if entry.output.is_empty() {
            &entry.source
        } else {
            &entry.output
        };
        let tokens = estimate_tokens(&entry.content);
        let summary = extract_summary(&entry.content, 120);
        let meta = if entry.kind.is_empty() {
            format!("~{tokens} tokens")
        } else {
            format!("~{tokens} tokens, {}", entry.kind)
        };
        if summary.is_empty() {
            lines.push(format!("- [{}]({rel_path}) ({meta})", entry.source));
        } else {
            lines.push(format!(
                "- [{}]({rel_path}) ({meta}): {summary}",
                entry.source
            ));
        }
    }

    format!("{}\n", lines.join("\n"))
}

/// Return the byte index of the `max_chars`-th Unicode scalar value, or `s.len()`.
fn byte_index_for_chars(s: &str, max_chars: usize) -> usize {
    s.char_indices()
        .nth(max_chars)
        .map_or(s.len(), |(idx, _)| idx)
}

/// Concatenate converted Markdown documents into `llms-full.txt`, truncating to
/// `token_budget` when `Some(budget)` with `budget > 0` is provided.
pub fn build_llms_full_txt(entries: &[DocEntry], token_budget: Option<usize>) -> String {
    if entries.is_empty() {
        return String::new();
    }

    let separator = "\n\n---\n\n";
    let Some(budget) = token_budget.filter(|&b| b > 0) else {
        return entries
            .iter()
            .map(|e| e.content.as_str())
            .collect::<Vec<_>>()
            .join(separator);
    };

    let max_chars = budget.saturating_mul(4);
    let sep_chars = separator.chars().count();
    let notice_chars = TRUNCATION_NOTICE.chars().count();
    let mut parts: Vec<String> = Vec::new();
    let mut current_chars = 0usize;

    for entry in entries {
        let doc = entry.content.as_str();
        let doc_chars = doc.chars().count();
        let (prefix, prefix_chars) = if parts.is_empty() {
            ("", 0)
        } else {
            (separator, sep_chars)
        };
        let needed_chars = prefix_chars.saturating_add(doc_chars);
        if current_chars.saturating_add(needed_chars) <= max_chars {
            parts.push(format!("{prefix}{doc}"));
            current_chars += needed_chars;
            continue;
        }

        let remaining_chars = max_chars
            .saturating_sub(current_chars)
            .saturating_sub(prefix_chars)
            .saturating_sub(notice_chars);

        if remaining_chars >= 40 {
            let bound = byte_index_for_chars(doc, remaining_chars);
            let mut snippet = &doc[..bound];
            let cut = snippet
                .rfind('\n')
                .into_iter()
                .chain(snippet.rfind(' '))
                .max();
            if let Some(pos) = cut {
                // Compare char counts, not byte offsets, to match Python's `cut > remaining // 2`.
                if snippet[..pos].chars().count() > remaining_chars / 2 {
                    snippet = &snippet[..pos];
                }
            }
            parts.push(format!(
                "{prefix}{}{TRUNCATION_NOTICE}",
                snippet.py_trim_end()
            ));
        } else if parts.is_empty() {
            let budget_chars = max_chars.saturating_sub(notice_chars);
            if budget_chars > 0 {
                let bound = byte_index_for_chars(doc, budget_chars);
                parts.push(format!("{}{TRUNCATION_NOTICE}", doc[..bound].py_trim_end()));
            } else {
                let bound = byte_index_for_chars(doc, max_chars);
                parts.push(doc[..bound].to_string());
            }
        }
        break;
    }

    let mut result = parts.concat();
    if !result.is_empty() && estimate_tokens(&result) > budget {
        let bound = byte_index_for_chars(&result, max_chars);
        result.truncate(bound);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn estimate_tokens_handles_empty_and_prose() {
        assert_eq!(estimate_tokens(""), 0);
        assert_eq!(estimate_tokens("hi"), 1);
        assert_eq!(estimate_tokens("12345678"), 2);
        // Ties round to even, like Python: 10/4=2.5 -> 2, 14/4=3.5 -> 4.
        assert_eq!(estimate_tokens("0123456789"), 2);
        assert_eq!(estimate_tokens("01234567890123"), 4);
    }

    #[test]
    fn expand_braces_caps_exponential_blowup() {
        let simple = expand_braces("docs/{a,b}/{1,2}.md", 16);
        assert_eq!(
            simple,
            vec!["docs/a/1.md", "docs/a/2.md", "docs/b/1.md", "docs/b/2.md",]
        );

        let blowup = expand_braces("{a,b}{c,d}{e,f}{g,h}{i,j}{k,l}", 5);
        assert_eq!(blowup.len(), 5);
        assert_eq!(expand_braces("{a,b}", 0), Vec::<String>::new());
    }

    #[test]
    fn compact_markdown_preserves_fenced_code_blocks() {
        let input = concat!(
            "# Title   \n\n\n\n",
            "Hello    world   \n\n\n",
            "```python   \n",
            "def f():   \n\n\n",
            "    x =   1   \n",
            "```\n\n\n",
            "~~~bash\n",
            "echo   \"keep   spaces\"   \n\n\n",
            "~~~\n\n\n",
            "After   fence.\n"
        );
        let expected = concat!(
            "# Title\n\n",
            "Hello world\n\n",
            "```python   \n",
            "def f():   \n\n\n",
            "    x =   1   \n",
            "```\n\n",
            "~~~bash\n",
            "echo   \"keep   spaces\"   \n\n\n",
            "~~~\n\n",
            "After fence.\n"
        );
        assert_eq!(compact_markdown(input), expected);
    }

    #[test]
    fn csv_to_markdown_preserves_na_literals_drops_blank_rows_and_escapes_pipes() {
        let csv = concat!(
            "code,meaning,note\n",
            "NA,North America,a|b\n",
            "   ,   ,   \n",
            "N/A,Not Applicable,\"hello\nworld\"\n",
            "null,Literal null,None\n"
        );
        let md = csv_to_markdown(csv, "Regions");
        let expected = concat!(
            "## Regions\n\n",
            "| code | meaning | note |\n",
            "| --- | --- | --- |\n",
            "| NA | North America | a\\|b |\n",
            "| N/A | Not Applicable | hello world |\n",
            "| null | Literal null | None |\n"
        );
        assert_eq!(md, expected);
    }

    #[test]
    fn html_to_markdown_converts_headings_links_lists_and_strips_scripts() {
        let html = concat!(
            "<html><head><script>alert(1)</script><style>body{}</style></head>",
            "<body><h1>Guide</h1>",
            "<p>Read the <a href=\"https://example.com\">docs</a> and <strong>enjoy</strong>.</p>",
            "<ul><li>First &amp; best</li><li>Second</li></ul>",
            "</body></html>"
        );
        let md = html_to_markdown(html);
        assert!(md.contains("# Guide"));
        assert!(md.contains("[docs](https://example.com)"));
        assert!(md.contains("**enjoy**"));
        assert!(md.contains("- First & best"));
        assert!(md.contains("- Second"));
        assert!(!md.contains("alert(1)"));
        assert!(!md.contains("body{}"));
    }

    #[test]
    fn build_llms_txt_and_full_txt_budget_truncation() {
        let entries = vec![
            DocEntry {
                source: "a.pdf".to_string(),
                output: "out/a.md".to_string(),
                kind: "pdf".to_string(),
                content: "# Alpha\n\nFirst document summary line.".to_string(),
            },
            DocEntry {
                source: "b.csv".to_string(),
                output: "out/b.md".to_string(),
                kind: "csv".to_string(),
                content: "Second document with plenty of words to exceed a small token budget easily when concatenated with the first document in llms-full.txt output.".to_string(),
            },
        ];

        let index = build_llms_txt(&entries);
        assert!(index.contains("# Docs to Markdown"));
        assert!(index.contains("Converted 2 file(s)"));
        assert!(index.contains("- [a.pdf](out/a.md)"));
        assert!(index.contains("First document summary line."));
        assert!(index.contains("- [b.csv](out/b.md)"));

        let full_unbounded = build_llms_full_txt(&entries, None);
        assert!(full_unbounded.contains("\n\n---\n\n"));
        assert!(!full_unbounded.contains(TRUNCATION_NOTICE));

        // Budget of 35 tokens => 140 chars max; first doc fits, second is truncated with notice.
        let full_budgeted = build_llms_full_txt(&entries, Some(35));
        assert!(full_budgeted.contains("First document summary line."));
        assert!(full_budgeted.contains(TRUNCATION_NOTICE));
        assert!(estimate_tokens(&full_budgeted) <= 35);
    }

    #[test]
    fn html_to_markdown_preserves_generics_inside_pre_code() {
        let html = "<pre><code>fn demo() -&gt; Vec&lt;String&gt; { vec![] }</code></pre>";
        let md = html_to_markdown(html);
        assert!(
            md.contains("Vec<String>"),
            "expected <String> to survive tag stripping inside <pre><code>, got: {md}"
        );
    }

    #[test]
    fn estimate_tokens_counts_chars_not_utf8_bytes() {
        // 4 multi-byte emoji characters => 16 UTF-8 bytes, 4 chars => 1 token.
        assert_eq!(estimate_tokens("🚀🎉🔥✨"), 1);
    }

    #[test]
    fn extract_summary_handles_unclosed_hr() {
        let doc = "---\nActual summary line after horizontal rule.\n";
        assert_eq!(
            extract_summary(doc, 120),
            "Actual summary line after horizontal rule."
        );
    }

    #[test]
    fn compact_markdown_empty_returns_empty() {
        assert_eq!(compact_markdown(""), "");
        assert_eq!(compact_markdown("   \n\n\t \n"), "");
    }

    #[test]
    fn build_llms_full_txt_counts_utf8_chars_not_bytes() {
        // 40 emoji = 40 chars (10 tokens), 160 UTF-8 bytes.
        // With budget=25 (100 chars), both 40-char docs (80 + 7 sep = 87 chars <= 100) fit!
        let emoji_doc = "🚀".repeat(40);
        let entries = vec![
            DocEntry {
                source: "a.md".to_string(),
                output: "out/a.md".to_string(),
                kind: "text".to_string(),
                content: emoji_doc.clone(),
            },
            DocEntry {
                source: "b.md".to_string(),
                output: "out/b.md".to_string(),
                kind: "text".to_string(),
                content: emoji_doc,
            },
        ];
        let full = build_llms_full_txt(&entries, Some(25));
        assert!(full.contains("\n\n---\n\n"));
        assert!(!full.contains(TRUNCATION_NOTICE));
        assert!(estimate_tokens(&full) <= 25);
    }

    #[test]
    fn compact_markdown_treats_info_separators_as_space_like_python() {
        assert_eq!(compact_markdown("x\u{1c}  y"), "x\u{1c}  y\n");
        assert_eq!(compact_markdown("x  y"), "x y\n");
    }

    #[test]
    fn py_trim_matches_python_strip_for_info_separators() {
        assert_eq!("b\u{1f}\u{1c} \n".py_trim_end(), "b");
        assert_eq!("\u{1d}\u{a0}x\u{3000}".py_trim(), "x");
    }

    #[test]
    fn build_llms_full_txt_word_cut_uses_char_index_like_python() {
        let entry = |content: String| DocEntry {
            source: "a.md".to_string(),
            output: String::new(),
            kind: "text".to_string(),
            content,
        };
        let entries = vec![
            entry("x".repeat(40)),
            entry(format!("{} {}", "a".repeat(30), "🚀".repeat(100))),
        ];
        // Matches Python build_llms_full_txt on the same input: cut at the space.
        let expected = format!(
            "{}\n\n---\n\n{}{TRUNCATION_NOTICE}",
            "x".repeat(40),
            "a".repeat(30)
        );
        assert_eq!(build_llms_full_txt(&entries, Some(35)), expected);
    }
}
