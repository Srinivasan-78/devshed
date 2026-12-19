// Browser port of src/convert.py. Every conversion runs locally in the page:
// no upload endpoint exists, because the host serves static files only.

import * as pdfjs from "https://cdn.jsdelivr.net/npm/pdfjs-dist@4.7.76/build/pdf.min.mjs";

pdfjs.GlobalWorkerOptions.workerSrc =
  "https://cdn.jsdelivr.net/npm/pdfjs-dist@4.7.76/build/pdf.worker.min.mjs";

const IMAGE_EXTS = new Set(["png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp", "gif"]);
const SHEET_EXTS = new Set(["xlsx", "xlsm", "xlsb", "xls", "ods"]);
const TEXT_EXTS = new Set(["txt", "md", "markdown", "rst", "log"]);
const HTML_EXTS = new Set(["html", "htm", "xml"]);
// Binary Word and PowerPoint need LibreOffice, which has no browser equivalent.
// Binary .xls is different: SheetJS reads BIFF directly, so it stays supported.
const NEEDS_LIBREOFFICE = new Set(["doc", "ppt"]);

// Bounded async concurrency pool of 4 for file and page conversions.
const CONCURRENCY = 4;
const OCR_WORKERS = Math.max(1, Math.min(3, CONCURRENCY - 1));

const MODEL_CONTEXTS = [
  { name: "GPT-4o", limit: 128_000, label: "128k", costPer1M: 2.50 },
  { name: "Claude", limit: 200_000, label: "200k", costPer1M: 3.00 },
  { name: "Gemini", limit: 1_000_000, label: "1M", costPer1M: 1.25 },
];

const state = { results: [], busy: false };

// ---------------------------------------------------------------------------
// Markdown post-processing (identical rules to the Action)
// ---------------------------------------------------------------------------

function stripRepeatedLines(pages) {
  if (pages.length < 3) return pages;

  const edgeLines = (page, top) => {
    const lines = page.split("\n").map((l) => l.trim()).filter(Boolean);
    return top ? lines.slice(0, 2) : lines.slice(-2);
  };

  const counts = new Map();
  for (const page of pages) {
    const edges = new Set([...edgeLines(page, true), ...edgeLines(page, false)]);
    for (const line of edges) counts.set(line, (counts.get(line) || 0) + 1);
  }

  const threshold = Math.max(3, Math.floor(pages.length * 0.6));
  const boilerplate = new Set();
  for (const [line, count] of counts) {
    if (count >= threshold && line.length < 120) boilerplate.add(line);
  }
  if (boilerplate.size === 0) return pages;

  return pages.map((page) =>
    page.split("\n").filter((line) => !boilerplate.has(line.trim())).join("\n")
  );
}

function compactProse(text) {
  let out = text.replace(/[ \t]+\n/g, "\n");
  out = out.replace(/\n{3,}/g, "\n\n");
  // Leading indentation is kept: it carries nested-list and code-block structure.
  out = out.replace(/(?<=\S)[ \t]{2,}/g, " ");
  // Long runs of table padding or underscores carry no information.
  out = out.replace(/([-_=*])\1{6,}/g, (_, char) => char.repeat(3));
  return out;
}

function compactMarkdown(text) {
  const normalized = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const out = [];
  const proseLines = [];
  let fenceChar = "";
  let fenceLen = 0;
  let hadFenceBefore = false;

  const flushProse = (fenceAfter) => {
    if (proseLines.length === 0) return;
    let chunk = proseLines.join("\n");
    proseLines.length = 0;
    if (hadFenceBefore) chunk = "\n" + chunk;
    if (fenceAfter) chunk = chunk + "\n";
    let compacted = compactProse(chunk);
    if (hadFenceBefore && compacted.startsWith("\n")) compacted = compacted.slice(1);
    if (fenceAfter && compacted.endsWith("\n")) compacted = compacted.slice(0, -1);
    out.push(compacted);
  };

  for (const line of normalized.split("\n")) {
    if (!fenceChar) {
      const match = line.match(/^[ ]{0,3}(`{3,}|~{3,})/);
      if (match) {
        const fence = match[1];
        if (fence[0] !== "`" || !line.slice(match[0].length).includes("`")) {
          flushProse(true);
          fenceChar = fence[0];
          fenceLen = fence.length;
          out.push(line);
          continue;
        }
      }
      proseLines.push(line);
    } else {
      out.push(line);
      const closeMatch = line.match(/^[ ]{0,3}(`{3,}|~{3,})[ \t]*$/);
      if (closeMatch) {
        const closeFence = closeMatch[1];
        if (closeFence[0] === fenceChar && closeFence.length >= fenceLen) {
          fenceChar = "";
          fenceLen = 0;
          hadFenceBefore = true;
        }
      }
    }
  }

  flushProse(false);
  return out.join("\n").trim() + "\n";
}

// Rough token estimate: about four characters per token for English prose.
const approxTokens = (text) => Math.max(1, Math.round(text.length / 4));

function yamlQuote(value) {
  return (
    '"' +
    value.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\r/g, "\\r").replace(/\n/g, "\\n") +
    '"'
  );
}

function frontMatter(result) {
  return (
    "---\n" +
    `source: ${yamlQuote(basename(result.source))}\n` +
    `source_path: ${yamlQuote(result.source)}\n` +
    `kind: ${yamlQuote(result.kind)}\n` +
    `pages: ${result.pages}\n` +
    `ocr: ${result.ocrUsed}\n` +
    "---\n\n"
  );
}

const basename = (path) => path.split("/").pop();
const extension = (path) => (basename(path).split(".").length > 1 ? basename(path).split(".").pop().toLowerCase() : "");

// ---------------------------------------------------------------------------
// OCR worker pool
// ---------------------------------------------------------------------------

const ocrPool = { lang: "", workers: [], idle: [], queue: [], pending: 0 };

async function resetOcrPool(lang) {
  if (ocrPool.lang === lang) return;
  await Promise.all(ocrPool.workers.map((worker) => worker.terminate()));
  ocrPool.workers = [];
  ocrPool.idle = [];
  ocrPool.queue = [];
  ocrPool.lang = lang;
}

async function acquireOcrWorker() {
  if (ocrPool.idle.length > 0) return ocrPool.idle.pop();
  // Count creations in flight too, or concurrent callers all pass this check.
  if (ocrPool.workers.length + ocrPool.pending < OCR_WORKERS) {
    ocrPool.pending += 1;
    try {
      const worker = await Tesseract.createWorker(ocrPool.lang.split("+"));
      ocrPool.workers.push(worker);
      return worker;
    } catch (error) {
      // Hand the freed slot to a queued caller so it retries instead of hanging.
      const waiting = ocrPool.queue.shift();
      if (waiting) waiting(null);
      throw error;
    } finally {
      ocrPool.pending -= 1;
    }
  }
  const worker = await new Promise((resolve) => ocrPool.queue.push(resolve));
  return worker || acquireOcrWorker();
}

function releaseOcrWorker(worker) {
  const waiting = ocrPool.queue.shift();
  if (waiting) waiting(worker);
  else ocrPool.idle.push(worker);
}

async function ocrImage(source) {
  const worker = await acquireOcrWorker();
  try {
    const { data } = await worker.recognize(source);
    return (data.text || "").trim();
  } finally {
    releaseOcrWorker(worker);
  }
}

// ---------------------------------------------------------------------------
// Per format converters
// ---------------------------------------------------------------------------

async function openPdfDoc(buffer) {
  try {
    return await pdfjs.getDocument({ data: buffer.slice(0), isEvalSupported: false }).promise;
  } catch (err) {
    const msg = err && err.message ? err.message : "";
    if (/worker|security|network|importScripts|script/i.test(msg)) {
      return await pdfjs.getDocument({ data: buffer.slice(0), disableWorker: true, isEvalSupported: false }).promise;
    }
    throw err;
  }
}

async function convertPdf(file, cfg, result) {
  const buffer = await file.arrayBuffer();
  const doc = await openPdfDoc(buffer);
  result.pages = doc.numPages;

  const zoom = cfg.ocrDpi / 72;
  const pages = new Array(doc.numPages).fill("");
  const pageNumbers = Array.from({ length: doc.numPages }, (_, i) => i + 1);
  let ocrBroken = false;
  let ocrWarned = false;

  try {
    await runPool(pageNumbers, CONCURRENCY, async (index) => {
      const page = await doc.getPage(index);
      try {
        const content = await page.getTextContent();
        let text = joinTextItems(content.items).trim();

        const needsOcr =
          cfg.ocr === "always" || (cfg.ocr === "auto" && text.length < cfg.minCharsPerPage);

        if (needsOcr && !ocrBroken) {
          const canvas = await renderPage(page, zoom);
          try {
            const ocrText = await ocrImage(canvas);
            // Keep whichever extraction actually produced more content.
            if (ocrText.length > text.length) {
              text = ocrText;
              result.ocrUsed = true;
            }
          } catch (error) {
            // Like the Action without tesseract: warn and keep the text layer.
            ocrBroken = true;
            if (!ocrWarned) {
              ocrWarned = true;
              result.warnings.push(`OCR unavailable (${error.message}), OCR skipped`);
            }
          } finally {
            canvas.width = 0;
            canvas.height = 0;
          }
        }
        pages[index - 1] = text;
      } finally {
        page.cleanup();
      }
    });
  } finally {
    await doc.destroy();
  }

  const cleaned = cfg.compact ? stripRepeatedLines(pages) : pages;
  return cleaned
    .map((text, index) => (text.trim() ? `## Page ${index + 1}\n\n${text.trim()}` : ""))
    .filter(Boolean)
    .join("\n\n");
}

// pdf.js returns positioned fragments, so line breaks have to be rebuilt.
function joinTextItems(items) {
  let out = "";
  for (const item of items) {
    out += item.str;
    if (item.hasEOL) out += "\n";
    else if (item.str && !item.str.endsWith(" ")) out += " ";
  }
  return out;
}

async function renderPage(page, zoom) {
  const viewport = page.getViewport({ scale: zoom });
  const canvas = document.createElement("canvas");
  canvas.width = Math.ceil(viewport.width);
  canvas.height = Math.ceil(viewport.height);
  await page.render({ canvasContext: canvas.getContext("2d"), viewport }).promise;
  return canvas;
}

async function convertImage(file, cfg, result) {
  const text = await ocrImage(file);
  result.ocrUsed = Boolean(text);
  return text;
}

async function convertSheet(file, cfg, result) {
  if (typeof XLSX === "undefined") {
    throw new Error("Spreadsheet library (SheetJS) failed to load from CDN.");
  }
  const buffer = await file.arrayBuffer();
  const book = XLSX.read(buffer, { type: "array", raw: false });
  return sheetsToMarkdown(book, result);
}

async function convertCsv(file, cfg, result) {
  if (typeof XLSX === "undefined") {
    throw new Error("Spreadsheet library (SheetJS) failed to load from CDN.");
  }
  const text = await file.text();
  const separator = file.name.toLowerCase().endsWith(".tsv") ? "\t" : ",";
  // raw: true keeps every cell a string (no "00123" -> 123 or date coercion), like pandas dtype=str.
  const book = XLSX.read(text, { type: "string", raw: true, FS: separator });
  const fallbackName = file.name.replace(/\.[^.]+$/, "");
  return sheetsToMarkdown(book, result, fallbackName, true);
}

function sheetsToMarkdown(book, result, fallbackName = "Sheet1", useFallbackHeading = false) {
  const blocks = [];
  for (const name of book.SheetNames.length ? book.SheetNames : [fallbackName]) {
    const sheet = book.Sheets[name];
    if (!sheet) continue;
    const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, blankrows: false, defval: "" });
    const table = rowsToMarkdownTable(rows);
    if (!table) continue;
    result.pages += 1;
    const heading = useFallbackHeading ? fallbackName : name;
    blocks.push(`## ${heading}\n\n${table}`);
  }
  return blocks.join("\n\n");
}

function rowsToMarkdownTable(rows) {
  const trimmed = rows.filter((row) => row.some((cell) => String(cell).trim() !== ""));
  if (trimmed.length === 0) return "";

  // reduce, not Math.max(...spread): spreading a very large sheet overflows the call stack.
  const width = trimmed.reduce((max, row) => Math.max(max, row.length), 0);
  // Columns that are empty in every row only add separator noise.
  const keep = [];
  for (let column = 0; column < width; column += 1) {
    if (trimmed.some((row) => String(row[column] ?? "").trim() !== "")) keep.push(column);
  }

  const cell = (row, column) =>
    String(row[column] ?? "").replace(/\\/g, "\\\\").replace(/\|/g, "\\|").replace(/\r\n|\r|\n/g, " ").trim();

  const [head, ...body] = trimmed;
  return [
    `| ${keep.map((c) => cell(head, c)).join(" | ")} |`,
    `| ${keep.map(() => "---").join(" | ")} |`,
    ...body.map((row) => `| ${keep.map((c) => cell(row, c)).join(" | ")} |`),
  ].join("\n");
}

let _turndown = null;
function getTurndown() {
  if (!_turndown) {
    if (typeof TurndownService === "undefined") {
      throw new Error("HTML-to-Markdown library (turndown) failed to load from CDN.");
    }
    _turndown = new TurndownService({ headingStyle: "atx", codeBlockStyle: "fenced" });
  }
  return _turndown;
}

async function convertDocx(file) {
  if (typeof mammoth === "undefined") {
    throw new Error("DOCX library (mammoth) failed to load from CDN.");
  }
  const buffer = await file.arrayBuffer();
  const { value } = await mammoth.convertToHtml({ arrayBuffer: buffer });
  return getTurndown().turndown(value);
}

async function convertPptx(file, cfg, result) {
  if (typeof JSZip === "undefined") {
    throw new Error("ZIP library (JSZip) failed to load from CDN.");
  }
  const zip = await JSZip.loadAsync(await file.arrayBuffer());
  const slides = Object.keys(zip.files)
    .filter((path) => /^ppt\/slides\/slide\d+\.xml$/.test(path))
    .sort((a, b) => slideNumber(a) - slideNumber(b));

  const blocks = [];
  for (const path of slides) {
    const xml = await zip.file(path).async("string");
    const text = pptxSlideText(xml);
    result.pages += 1;
    if (text.trim()) blocks.push(`## Slide ${slideNumber(path)}\n\n${text.trim()}`);
  }
  return blocks.join("\n\n");
}

const slideNumber = (path) => Number(path.match(/slide(\d+)\.xml$/)[1]);

function pptxSlideText(xml) {
  const doc = new DOMParser().parseFromString(xml, "application/xml");
  const lines = [];
  for (const paragraph of doc.getElementsByTagNameNS("*", "p")) {
    const runs = paragraph.getElementsByTagNameNS("*", "t");
    const line = Array.from(runs).map((run) => run.textContent).join("").trim();
    if (line) lines.push(line);
  }
  return lines.join("\n\n");
}

async function convertHtml(file) {
  return getTurndown().turndown(await file.text());
}

async function convertFile(file, path, cfg, result) {
  const ext = extension(path);

  if (NEEDS_LIBREOFFICE.has(ext)) {
    throw new Error(
      `.${ext} needs LibreOffice, which cannot run in a browser. Use the GitHub Action for this format.`
    );
  }
  if (ext === "pdf") {
    result.kind = "pdf";
    return convertPdf(file, cfg, result);
  }
  if (IMAGE_EXTS.has(ext)) {
    result.kind = "image";
    if (cfg.ocr === "off") {
      result.warnings.push("ocr disabled, image produced no text");
      return "";
    }
    return convertImage(file, cfg, result);
  }
  if (ext === "csv" || ext === "tsv") {
    result.kind = "spreadsheet";
    return convertCsv(file, cfg, result);
  }
  if (SHEET_EXTS.has(ext)) {
    result.kind = "spreadsheet";
    return convertSheet(file, cfg, result);
  }
  if (ext === "docx") {
    result.kind = "document";
    return convertDocx(file);
  }
  if (ext === "pptx") {
    result.kind = "document";
    return convertPptx(file, cfg, result);
  }
  if (HTML_EXTS.has(ext)) {
    result.kind = "document";
    return convertHtml(file);
  }
  if (TEXT_EXTS.has(ext)) {
    result.kind = "text";
    return file.text();
  }
  throw new Error(`unsupported file type .${ext || "(none)"}`);
}

// ---------------------------------------------------------------------------
// Input expansion: plain files, dropped folders, and zip archives
// ---------------------------------------------------------------------------

const SKIP_ENTRY = /(^|\/)(__MACOSX\/|\.DS_Store$|~\$|\._)/;

const MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024;

function sanitizeZipPath(entryPath) {
  return entryPath
    .split(/[\\/]/)
    .filter((seg) => seg && seg !== "." && seg !== "..")
    .join("/");
}

async function expandInputs(files) {
  const inputs = [];
  for (const file of files) {
    const path = file.webkitRelativePath || file.name;
    if (extension(path) !== "zip") {
      inputs.push({ file, path });
      continue;
    }
    // One level only: a zip inside a zip is left alone rather than recursed into.
    const stem = basename(path).replace(/\.zip$/i, "");
    const start = inputs.length;
    try {
      if (typeof JSZip === "undefined") {
        throw new Error("ZIP library (JSZip) failed to load from CDN.");
      }
      const zip = await JSZip.loadAsync(file);
      let totalBytes = 0;
      for (const [entryPath, entry] of Object.entries(zip.files)) {
        if (entry.dir || SKIP_ENTRY.test(entryPath)) continue;
        const safeRel = sanitizeZipPath(entryPath);
        if (!safeRel) continue;
        const declaredSize = entry._data?.uncompressedSize;
        if (typeof declaredSize === "number" && totalBytes + declaredSize > MAX_ZIP_UNCOMPRESSED_BYTES) {
          throw new Error(`zip archive ${basename(path)} exceeds ${MAX_ZIP_UNCOMPRESSED_BYTES / (1024 * 1024)} MB uncompressed limit`);
        }
        const blob = await entry.async("blob");
        totalBytes += blob.size;
        if (totalBytes > MAX_ZIP_UNCOMPRESSED_BYTES) {
          throw new Error(`zip archive ${basename(path)} exceeds ${MAX_ZIP_UNCOMPRESSED_BYTES / (1024 * 1024)} MB uncompressed limit`);
        }
        inputs.push({
          file: new File([blob], basename(safeRel)),
          path: `${stem}/${safeRel}`,
        });
      }
    } catch (error) {
      // A corrupt or oversized archive fails as one row; the rest of the batch still runs.
      inputs.length = start;
      inputs.push({ file, path, error });
    }
  }
  return inputs;
}

// ---------------------------------------------------------------------------
// Orchestration
// ---------------------------------------------------------------------------

function readConfig() {
  const rawDpi = Number(document.getElementById("ocr-dpi").value);
  return {
    ocr: document.getElementById("ocr").value,
    ocrLang: document.getElementById("ocr-lang").value.trim() || "eng",
    ocrDpi: Number.isFinite(rawDpi) && rawDpi > 0 ? Math.min(Math.max(rawDpi, 72), 600) : 200,
    minCharsPerPage: Math.max(0, Number(document.getElementById("min-chars").value) || 0),
    compact: document.getElementById("compact").checked,
  };
}

const usedOutputNames = new Set();

function outputNameFor(path) {
  const base = path.replace(/\.[^.]+$/, "");
  let candidate = `${base}.md`;
  // Two inputs may differ only by extension, so disambiguate collisions.
  let counter = 2;
  while (usedOutputNames.has(candidate)) {
    candidate = `${base}-${counter}.md`;
    counter += 1;
  }
  usedOutputNames.add(candidate);
  return candidate;
}

// Run `worker` over `items` with at most `limit` in flight, preserving order.
async function runPool(items, limit, worker) {
  let next = 0;
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    for (let index = next++; index < items.length; index = next++) {
      await worker(items[index], index);
    }
  });
  await Promise.all(runners);
}

async function run(files) {
  if (state.busy) {
    setStatus(`still converting: ${files.length} new file(s) ignored, add them again when this batch finishes`);
    return;
  }
  state.busy = true;
  setBusy(true);

  const cfg = readConfig();
  setStatus("reading input…");

  let inputs;
  try {
    inputs = await expandInputs(files);
  } catch (error) {
    setStatus(`could not read input: ${error.message}`);
    state.busy = false;
    setBusy(false);
    return;
  }

  if (cfg.ocr !== "off") await resetOcrPool(cfg.ocrLang);

  // Reserve a row per input up front so the table keeps the drop order even
  // though conversions finish out of order.
  const slots = inputs.map(({ file, path }) => ({
    source: path,
    output: outputNameFor(path),
    status: "pending",
    kind: "",
    ocrUsed: false,
    pages: 0,
    sourceBytes: file.size,
    markdownChars: 0,
    approxTokens: 0,
    error: "",
    warnings: [],
    blob: null,
  }));
  state.results.push(...slots);
  render();

  let done = 0;
  const tick = () => setStatus(`converting ${done} of ${inputs.length}…`);
  tick();

  await runPool(inputs, CONCURRENCY, async ({ file, path, error: inputError }, index) => {
    const result = slots[index];
    result.status = "converting";
    render();

    let markdown = "";
    try {
      if (inputError) throw inputError;
      markdown = await convertFile(file, path, cfg, result);
    } catch (error) {
      result.status = "failed";
      result.error = `${error.name}: ${error.message}`;
      usedOutputNames.delete(result.output);
      result.output = "";
      done += 1;
      tick();
      render();
      return;
    }

    if (cfg.compact) markdown = compactMarkdown(markdown);
    result.status = markdown.trim() ? "converted" : "empty";
    if (result.status === "empty") result.error = "no text extracted";

    const document_ = `${frontMatter(result)}# ${basename(path)}\n\n${markdown}`;
    result.markdownChars = document_.length;
    result.approxTokens = approxTokens(document_);
    // Hold the output as a Blob, not a string, so a large batch does not keep
    // every document alive on the JS heap.
    result.blob = new Blob([document_], { type: "text/markdown;charset=utf-8" });
    done += 1;
    tick();
    render();
  });

  setStatus("");
  state.busy = false;
  setBusy(false);
}

function totals() {
  const written = state.results.filter((r) => r.markdownChars);
  const sourceBytes = written.reduce((sum, r) => sum + r.sourceBytes, 0);
  const markdownChars = written.reduce((sum, r) => sum + r.markdownChars, 0);
  return {
    converted: state.results.filter((r) => r.status === "converted").length,
    tokens: state.results.reduce((sum, r) => sum + r.approxTokens, 0),
    savedPct: sourceBytes ? Math.max(0, (1 - markdownChars / sourceBytes) * 100) : 0,
  };
}

function manifest() {
  const { tokens, savedPct } = totals();
  const written = state.results.filter((r) => r.markdownChars);
  return JSON.stringify(
    {
      // Same snake_case keys as the Action's manifest.json.
      files: state.results.map((r) => ({
        source: r.source,
        output: r.output,
        status: r.status,
        kind: r.kind,
        ocr_used: r.ocrUsed,
        pages: r.pages,
        source_bytes: r.sourceBytes,
        markdown_chars: r.markdownChars,
        approx_tokens: r.approxTokens,
        error: r.error,
        warnings: r.warnings,
      })),
      totals: {
        converted: state.results.filter((r) => r.status === "converted").length,
        failed: state.results.filter((r) => r.status === "failed").length,
        empty: state.results.filter((r) => r.status === "empty").length,
        skipped: 0,
        approx_tokens: tokens,
        source_bytes: written.reduce((sum, r) => sum + r.sourceBytes, 0),
        markdown_chars: written.reduce((sum, r) => sum + r.markdownChars, 0),
        reduction_pct: Number(savedPct.toFixed(2)),
      },
    },
    null,
    2
  );
}

// ---------------------------------------------------------------------------
// UI
// ---------------------------------------------------------------------------

const resultsSection = document.getElementById("results");
const tableBody = document.querySelector("#table tbody");
const statusBox = document.getElementById("status");
const preview = document.getElementById("preview");
const previewRendered = document.getElementById("preview-rendered");
const previewModeRawBtn = document.getElementById("preview-mode-raw");
const previewModeRenderedBtn = document.getElementById("preview-mode-rendered");
const contextMeter = document.getElementById("context-meter");
let previewMode = "raw";
let currentPreviewText = "";
const remoteUrlInput = document.getElementById("remote-url");
const fetchUrlButton = document.getElementById("fetch-url");
const toolbarButtons = document.querySelectorAll(".toolbar button");

function setStatus(text) {
  statusBox.textContent = text;
  statusBox.hidden = !text;
}

function setBusy(busy) {
  for (const button of toolbarButtons) button.disabled = busy;
  if (fetchUrlButton) fetchUrlButton.disabled = busy;
}

let renderQueued = false;

function render() {
  // Conversions finish in bursts, so coalesce redraws into one frame.
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => {
    renderQueued = false;
    draw();
  });
}

function createRow(result) {
  const row = document.createElement("tr");
  row.append(
    cellNode(result.source),
    cellNode("-"),
    cellNode("-"),
    cellNode("no"),
    cellNode("-"),
    cellNode(result.status, result.status),
    document.createElement("td")
  );
  return row;
}

function updateRow(row, result, totalTokens = 0) {
  const cells = row.children;
  cells[1].textContent = result.kind || "-";
  cells[2].textContent = result.pages || "-";
  cells[3].textContent = result.ocrUsed ? "yes" : "no";

  const tokensCell = cells[4];
  if (result.approxTokens > 0) {
    const pct = totalTokens > 0 ? Math.min(100, (result.approxTokens / totalTokens) * 100) : 0;
    const pctLabel = pct < 1 && pct > 0 ? "<1%" : `${Math.round(pct)}%`;
    tokensCell.className = "token-cell";
    tokensCell.replaceChildren();
    const meta = document.createElement("div");
    meta.className = "token-meta";
    const countSpan = document.createElement("span");
    countSpan.textContent = result.approxTokens.toLocaleString();
    const pctSpan = document.createElement("span");
    pctSpan.className = "token-pct";
    pctSpan.textContent = pctLabel;
    meta.append(countSpan, pctSpan);

    const track = document.createElement("div");
    track.className = "token-bar-track";
    track.setAttribute("aria-hidden", "true");
    const fill = document.createElement("div");
    fill.className = "token-bar-fill";
    fill.style.width = `${pct.toFixed(1)}%`;
    track.appendChild(fill);

    tokensCell.append(meta, track);
  } else {
    tokensCell.className = "";
    tokensCell.textContent = "-";
  }

  const statusText = result.error || [result.status, ...result.warnings].join(" — ");
  cells[5].textContent = statusText;
  cells[5].className = result.status;

  const action = cells[6];
  if (result.blob && action.childElementCount === 0) {
    action.append(
      actionButton("Copy", async (button) => {
        await copyText(await result.blob.text(), button);
      }),
      actionButton("Download", () => saveBlob(basename(result.output), result.blob)),
      actionButton("View", async () => {
        setPreviewContent(await result.blob.text());
        const target = previewMode === "rendered" ? previewRendered : preview;
        target.scrollIntoView({ behavior: "smooth", block: "nearest" });
      })
    );
  }
}

function draw() {
  const { converted, tokens, savedPct } = totals();
  resultsSection.hidden = state.results.length === 0;
  if (state.results.length === 0) {
    tableBody.replaceChildren();
  } else {
    for (const result of state.results) {
      if (!result._row) {
        result._row = createRow(result);
        tableBody.append(result._row);
      }
      updateRow(result._row, result, tokens);
    }
  }

  document.getElementById("totals").textContent =
    `Converted ${converted} of ${state.results.length} files, about ${tokens.toLocaleString()} tokens ` +
    `(${savedPct.toFixed(1)}% smaller than the raw inputs).`;
  renderContextMeter(tokens);
}

function formatUsdCost(tokens, costPer1M) {
  if (!tokens || tokens <= 0) return "$0.00";
  const cost = (tokens / 1_000_000) * costPer1M;
  if (cost < 0.0001) return "<$0.0001";
  if (cost < 0.01) return `$${cost.toFixed(4)}`;
  return `$${cost.toFixed(2)}`;
}

function renderContextMeter(tokens) {
  if (!contextMeter) return;
  if (state.results.length === 0) {
    contextMeter.replaceChildren();
    return;
  }
  const badges = MODEL_CONTEXTS.map(({ name, limit, label, costPer1M }) => {
    const pct = (tokens / limit) * 100;
    const status = pct > 100 ? "Over" : pct > 80 ? "Tight" : "Fits";
    const cls = pct > 100 ? "fit-over" : pct > 80 ? "fit-tight" : "fit-ok";
    const badge = document.createElement("span");
    badge.className = `fit-badge ${cls}`;
    const pctText = pct < 0.1 && tokens > 0 ? "<0.1%" : `${pct.toFixed(1)}%`;
    const costText = formatUsdCost(tokens, costPer1M);
    badge.textContent = `${name} (${label}): ${pctText} — ${status} · ~${costText}`;
    return badge;
  });
  contextMeter.replaceChildren(...badges);
}

function cellNode(text, className) {
  const cell = document.createElement("td");
  cell.textContent = text;
  if (className) cell.className = className;
  return cell;
}

function actionButton(label, handler) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "ds-btn small";
  button.textContent = label;
  button.addEventListener("click", () => handler(button));
  return button;
}

// Assemble every converted document the same way the merged download does.
async function mergedMarkdown() {
  const parts = [];
  for (const result of state.results) {
    if (!result.blob) continue;
    parts.push(await result.blob.text());
  }
  return parts.join("\n\n---\n\n");
}

function escapeXml(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

async function mergedXml() {
  const docs = [];
  let index = 1;
  for (const result of state.results) {
    if (!result.blob) continue;
    const text = await result.blob.text();
    docs.push(
      `<document index="${index}">\n` +
      `<source>${escapeXml(result.source)}</source>\n` +
      `<document_content>\n${escapeXml(text)}\n</document_content>\n` +
      `</document>`
    );
    index += 1;
  }
  if (!docs.length) return "";
  return `<documents>\n${docs.join("\n")}\n</documents>`;
}

function escapeHtml(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sanitizeHref(rawUrl) {
  const trimmed = rawUrl.trim();
  if (trimmed.startsWith("#") || trimmed.startsWith("/")) return trimmed;
  try {
    const parsed = new URL(trimmed, "https://example.invalid");
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return trimmed;
    }
  } catch {
    return "#";
  }
  return "#";
}

function renderInlineMarkdown(escapedLine) {
  const codeSpans = [];
  let out = escapedLine.replace(/`([^`]+)`/g, (_, code) => {
    const token = `\u0000CODE${codeSpans.length}\u0000`;
    codeSpans.push(`<code>${code}</code>`);
    return token;
  });
  out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, url) => {
    const safeUrl = escapeHtml(sanitizeHref(url.replace(/&amp;/g, "&")));
    return `<a class="lnk" href="${safeUrl}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeSpans[Number(idx)]);
  return out;
}

function renderMarkdownSafe(markdown) {
  if (!markdown || !markdown.trim()) {
    return '<p class="md-empty">Select a converted file and click View to preview.</p>';
  }

  let body = markdown.replace(/\r\n?/g, "\n");
  let frontmatterHtml = "";
  const fmMatch = body.match(/^---\n([\s\S]*?)\n---\n?/);
  if (fmMatch) {
    frontmatterHtml = `<details class="md-frontmatter"><summary>Frontmatter</summary><pre>${escapeHtml(fmMatch[1])}</pre></details>`;
    body = body.slice(fmMatch[0].length);
  }

  const codeBlocks = [];
  body = body.replace(/```([^\n]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const token = `\u0000BLOCK${codeBlocks.length}\u0000`;
    const langAttr = lang.trim() ? ` class="language-${escapeHtml(lang.trim())}"` : "";
    codeBlocks.push(`<pre><code${langAttr}>${escapeHtml(code)}</code></pre>`);
    return token;
  });

  const lines = escapeHtml(body).split("\n");
  const html = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }

    const blockMatch = line.match(/^\u0000BLOCK(\d+)\u0000$/);
    if (blockMatch) {
      html.push(codeBlocks[Number(blockMatch[1])]);
      i += 1;
      continue;
    }

    const headingMatch = line.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      html.push(`<h${level}>${renderInlineMarkdown(headingMatch[2])}</h${level}>`);
      i += 1;
      continue;
    }

    if (/^(\*{3,}|-{3,}|_{3,})$/.test(line.trim())) {
      html.push("<hr>");
      i += 1;
      continue;
    }

    if (line.startsWith("&gt;")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].startsWith("&gt;")) {
        quoteLines.push(renderInlineMarkdown(lines[i].replace(/^&gt;\s?/, "")));
        i += 1;
      }
      html.push(`<blockquote><p>${quoteLines.join("<br>")}</p></blockquote>`);
      continue;
    }

    if (
      line.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
    ) {
      const parseCells = (rowLine) =>
        rowLine.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => renderInlineMarkdown(c.trim()));
      const headers = parseCells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        rows.push(parseCells(lines[i]));
        i += 1;
      }
      const ths = headers.map((h) => `<th>${h}</th>`).join("");
      const trs = rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
      html.push(`<table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`);
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
        i += 1;
      }
      html.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i += 1;
      }
      html.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const para = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,6})\s+/.test(lines[i]) &&
      !/^\u0000BLOCK\d+\u0000$/.test(lines[i]) &&
      !lines[i].startsWith("&gt;") &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      para.push(renderInlineMarkdown(lines[i]));
      i += 1;
    }
    html.push(`<p>${para.join("<br>")}</p>`);
  }

  return frontmatterHtml + html.join("\n");
}

function setPreviewContent(text) {
  currentPreviewText = text || "";
  preview.textContent = currentPreviewText;
  if (previewRendered) {
    previewRendered.innerHTML = renderMarkdownSafe(currentPreviewText);
  }
}

function setPreviewMode(mode) {
  previewMode = mode === "rendered" ? "rendered" : "raw";
  const isRendered = previewMode === "rendered";
  preview.hidden = isRendered;
  if (previewRendered) previewRendered.hidden = !isRendered;
  if (previewModeRawBtn) {
    previewModeRawBtn.classList.toggle("is-active", !isRendered);
    previewModeRawBtn.setAttribute("aria-pressed", String(!isRendered));
  }
  if (previewModeRenderedBtn) {
    previewModeRenderedBtn.classList.toggle("is-active", isRendered);
    previewModeRenderedBtn.setAttribute("aria-pressed", String(isRendered));
  }
}

const copyTimers = new WeakMap();

async function copyText(text, button) {
  const label = button ? (button.dataset.copyLabel ??= button.textContent) : "";
  try {
    await writeClipboard(text);
    if (button) flash(button, "Copied");
    else setStatus(`copied ${text.length.toLocaleString()} characters`);
  } catch (error) {
    if (button) flash(button, "Press Ctrl+C");
    setStatus(`could not copy automatically: ${error.message}. Please copy from the preview box.`);
  } finally {
    if (button) {
      clearTimeout(copyTimers.get(button));
      copyTimers.set(
        button,
        setTimeout(() => {
          button.textContent = label;
          copyTimers.delete(button);
        }, 1500)
      );
    }
  }
}

async function writeClipboard(text) {
  // navigator.clipboard needs a secure context, which file:// and plain http
  // outside localhost do not provide, so fall back to a selected textarea.
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.append(area);
  area.select();
  const copied = document.execCommand("copy");
  area.remove();
  if (!copied) throw new Error("clipboard blocked by the browser");
}

function flash(button, message) {
  button.textContent = message;
}

function saveBlob(name, blob) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.rel = "noopener";
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  setTimeout(() => {
    if (link.isConnected) link.remove();
  }, 100);
  // Revoking immediately can cancel the download in some browsers.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

document.getElementById("download-zip").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  setStatus("building zip…");
  let failed = false;
  try {
    if (typeof JSZip === "undefined") {
      throw new Error("ZIP library (JSZip) failed to load from CDN.");
    }
    const zip = new JSZip();
    for (const result of state.results) {
      if (result.blob) zip.file(result.output, result.blob);
    }
    zip.file("manifest.json", manifest());
    const archive = await zip.generateAsync({ type: "blob", compression: "DEFLATE" });
    saveBlob("markdown.zip", archive);
  } catch (error) {
    failed = true;
    setStatus(`could not build zip: ${error.message}`);
  } finally {
    button.disabled = false;
    if (!failed) setStatus("");
  }
});

function extractSummary(documentText, maxChars = 120) {
  const lines = documentText.replace(/\r\n/g, "\n").split("\n");
  let idx = 0;
  if (lines[0] && lines[0].trim() === "---") {
    idx = 1;
    while (idx < lines.length && lines[idx].trim() !== "---") idx += 1;
    idx += 1;
  }
  for (; idx < lines.length; idx += 1) {
    const line = lines[idx].trim();
    if (!line || line.startsWith("#") || line === "---") continue;
    if (line.length > maxChars) return `${line.slice(0, maxChars - 3).trimEnd()}...`;
    return line;
  }
  return "";
}

async function buildLlmsTxt(results) {
  const converted = results.filter((r) => r.status === "converted" && r.blob);
  const totalTokens = converted.reduce((sum, r) => sum + r.approxTokens, 0);
  const lines = [
    "# Docs to Markdown",
    "",
    `> Converted ${converted.length} file(s), ~${totalTokens.toLocaleString("en-US")} tokens total.`,
    "",
    "## Files",
    "",
  ];
  for (const result of converted) {
    const text = await result.blob.text();
    const summary = extractSummary(text);
    const meta = result.kind
      ? `~${result.approxTokens} tokens, ${result.kind}`
      : `~${result.approxTokens} tokens`;
    const target = result.output || result.source;
    lines.push(
      summary
        ? `- [${result.source}](${target}) (${meta}): ${summary}`
        : `- [${result.source}](${target}) (${meta})`
    );
  }
  return `${lines.join("\n")}\n`;
}

document.getElementById("download-llms").addEventListener("click", async () => {
  const hasConverted = state.results.some((r) => r.status === "converted" && r.blob);
  if (!hasConverted) return;
  const text = await buildLlmsTxt(state.results);
  saveBlob("llms.txt", new Blob([text], { type: "text/plain;charset=utf-8" }));
});

function splitIntoRagChunks(markdown, targetChars = 2000, overlapChars = 200) {
  const cleaned = (markdown || "").trim();
  if (!cleaned) return [];
  if (cleaned.length <= targetChars) return [cleaned];

  const chunks = [];
  let start = 0;
  while (start < cleaned.length) {
    let end = Math.min(cleaned.length, start + targetChars);
    if (end < cleaned.length) {
      const slice = cleaned.slice(start, end);
      const breakIdx = Math.max(slice.lastIndexOf("\n\n"), slice.lastIndexOf("\n"), slice.lastIndexOf(" "));
      if (breakIdx > Math.floor(targetChars * 0.5)) {
        end = start + breakIdx;
      }
    }
    const chunk = cleaned.slice(start, end).trim();
    if (chunk) chunks.push(chunk);
    if (end >= cleaned.length) break;
    const nextStart = end - overlapChars;
    start = nextStart > start ? nextStart : end;
  }
  return chunks;
}

const downloadJsonlBtn = document.getElementById("download-jsonl");
if (downloadJsonlBtn) {
  downloadJsonlBtn.addEventListener("click", async () => {
    const converted = state.results.filter((r) => r.status === "converted" && r.blob);
    if (!converted.length) return;
    const lines = [];
    for (const result of converted) {
      const md = await result.blob.text();
      const chunks = splitIntoRagChunks(md, 2000, 200);
      chunks.forEach((text, chunkIndex) => {
        lines.push(
          JSON.stringify({
            id: `${result.source}#chunk-${chunkIndex}`,
            source: result.source,
            chunk_index: chunkIndex,
            tokens: Math.max(1, Math.ceil(text.length / 4)),
            text,
          })
        );
      });
    }
    if (lines.length) {
      saveBlob(
        "rag-chunks.jsonl",
        new Blob([`${lines.join("\n")}\n`], { type: "application/x-ndjson;charset=utf-8" })
      );
    }
  });
}

document.getElementById("download-merged").addEventListener("click", async () => {
  const parts = [];
  for (const result of state.results) {
    if (!result.blob) continue;
    if (parts.length) parts.push("\n\n---\n\n");
    parts.push(result.blob);
  }
  if (parts.length) {
    saveBlob("context.md", new Blob(parts, { type: "text/markdown;charset=utf-8" }));
  }
});

document.getElementById("copy-merged").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const text = await mergedMarkdown();
  if (text) await copyText(text, button);
});

document.getElementById("copy-xml").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const xml = await mergedXml();
  if (xml) await copyText(xml, button);
});

if (previewModeRawBtn) {
  previewModeRawBtn.addEventListener("click", () => setPreviewMode("raw"));
}
if (previewModeRenderedBtn) {
  previewModeRenderedBtn.addEventListener("click", () => setPreviewMode("rendered"));
}

document.getElementById("copy-preview").addEventListener("click", async (event) => {
  if (currentPreviewText) await copyText(currentPreviewText, event.currentTarget);
});

document.getElementById("clear").addEventListener("click", () => {
  state.results = [];
  usedOutputNames.clear();
  setPreviewContent("");
  draw();
});

for (const id of ["picker", "folder-picker"]) {
  document.getElementById(id).addEventListener("change", (event) => {
    const files = Array.from(event.target.files);
    event.target.value = "";
    run(files);
  });
}

const drop = document.getElementById("drop");
for (const type of ["dragenter", "dragover"]) {
  drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.add("over");
  });
}
for (const type of ["dragleave", "drop"]) {
  drop.addEventListener(type, () => drop.classList.remove("over"));
}
drop.addEventListener("drop", async (event) => {
  event.preventDefault();
  run(await filesFromDataTransfer(event.dataTransfer));
});

// A dropped folder arrives as a directory entry, so walk it to reach the files.
async function filesFromDataTransfer(transfer) {
  if (!transfer) return [];
  const entries = transfer.items
    ? Array.from(transfer.items)
        .map((item) => (item.webkitGetAsEntry ? item.webkitGetAsEntry() : null))
        .filter(Boolean)
    : [];

  if (entries.length === 0) return Array.from(transfer.files || []);

  const files = [];
  const walk = async (entry, prefix) => {
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      Object.defineProperty(file, "webkitRelativePath", { value: prefix + entry.name });
      files.push(file);
      return;
    }
    const reader = entry.createReader();
    let batch;
    do {
      batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      for (const child of batch) await walk(child, `${prefix}${entry.name}/`);
    } while (batch.length > 0); // readEntries returns at most 100 entries per call
  };

  for (const entry of entries) await walk(entry, "");
  return files;
}

// ---------------------------------------------------------------------------
// GitHub Repo / Raw URL-to-Markdown
// ---------------------------------------------------------------------------

function makeVirtualFile(text, relPath, mime = "text/plain;charset=utf-8") {
  const file = new File([text], basename(relPath), { type: mime });
  Object.defineProperty(file, "webkitRelativePath", { value: relPath });
  return file;
}

function parseGitHubRepoSpec(raw) {
  const trimmed = raw.trim().replace(/\/+$/, "");
  const slugMatch = trimmed.match(/^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)$/);
  if (slugMatch) return { owner: slugMatch[1], repo: slugMatch[2] };
  try {
    const url = new URL(trimmed);
    if (url.hostname === "github.com" || url.hostname === "www.github.com") {
      const parts = url.pathname.split("/").filter(Boolean);
      if (parts.length === 2) return { owner: parts[0], repo: parts[1].replace(/\.git$/, "") };
    }
  } catch {
    // Not a URL; handled by caller.
  }
  return null;
}

function inferFilenameFromUrl(url, contentType = "", text = "") {
  const last = url.pathname.split("/").filter(Boolean).pop() || "remote";
  const looksHtml = /text\/html|application\/xhtml/i.test(contentType) || /^\s*<!doctype\s+html|^\s*<html/i.test(text);
  if (looksHtml && !/\.(html?|xhtml)$/i.test(last)) {
    return `${last.replace(/\.[^.]+$/, "") || "remote"}.html`;
  }
  if (/\.[a-z0-9]+$/i.test(last)) return last;
  return `${last}.md`;
}

async function fetchGitHubRepoFiles(owner, repo) {
  const headers = { Accept: "application/vnd.github+json" };
  const files = [];

  setStatus(`fetching ${owner}/${repo} README and docs…`);
  const readmeRes = await fetch(`https://api.github.com/repos/${owner}/${repo}/readme`, {
    headers: { Accept: "application/vnd.github.raw+json" },
  });
  if (readmeRes.ok) {
    const text = await readmeRes.text();
    files.push(makeVirtualFile(text, `${repo}/README.md`, "text/markdown"));
  } else if (readmeRes.status === 404) {
    // Repo may not have a README; continue to check docs/.
  } else {
    throw new Error(`GitHub API returned ${readmeRes.status} for ${owner}/${repo}`);
  }

  const docsRes = await fetch(`https://api.github.com/repos/${owner}/${repo}/contents/docs`, { headers });
  if (docsRes.ok) {
    const entries = await docsRes.json();
    if (Array.isArray(entries)) {
      const docEntries = entries
        .filter((entry) => entry.type === "file" && entry.download_url && /\.(md|markdown|txt|rst|html|htm|csv)$/i.test(entry.name))
        .slice(0, 25);
      await runPool(docEntries, CONCURRENCY, async (entry) => {
        const res = await fetch(entry.download_url);
        if (!res.ok) return;
        const text = await res.text();
        files.push(makeVirtualFile(text, `${repo}/docs/${entry.name}`));
      });
    }
  }

  if (files.length === 0) {
    throw new Error(`no README or docs/*.md found in ${owner}/${repo}`);
  }
  return files;
}

async function fetchRemoteUrl(raw) {
  const trimmed = raw.trim();
  if (!trimmed) throw new Error("enter a GitHub owner/repo or raw file URL");

  const gh = parseGitHubRepoSpec(trimmed);
  if (gh) return fetchGitHubRepoFiles(gh.owner, gh.repo);

  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("enter a valid owner/repo or http(s):// URL");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("only http: and https: URLs are supported");
  }

  setStatus(`fetching ${parsed.hostname} via edge worker…`);
  let text = "";
  let contentType = "";
  let fetchedViaEdge = false;
  try {
    const edgeRes = await fetch(`/devshed/api/fetch-url?url=${encodeURIComponent(parsed.href)}`);
    if (edgeRes.ok) {
      contentType = edgeRes.headers.get("content-type") || "";
      if (/application\/json/i.test(contentType)) {
        const data = await edgeRes.json();
        text = data.markdown ?? data.content ?? data.html ?? data.text ?? JSON.stringify(data);
        contentType = data.contentType || (data.html ? "text/html" : "text/plain");
        fetchedViaEdge = true;
      } else if (!/text\/html/i.test(contentType)) {
        text = await edgeRes.text();
        fetchedViaEdge = true;
      }
    }
  } catch {
    // Edge worker unavailable locally or blocked; fall back to direct fetch.
  }

  if (!fetchedViaEdge) {
    setStatus(`fetching ${parsed.hostname} directly…`);
    const res = await fetch(parsed.href);
    if (!res.ok) throw new Error(`remote server returned ${res.status}`);
    contentType = res.headers.get("content-type") || "";
    text = await res.text();
  }

  const name = inferFilenameFromUrl(parsed, contentType, text);
  return [makeVirtualFile(text, name)];
}

async function handleRemoteFetch() {
  if (!remoteUrlInput) return;
  if (state.busy) {
    setStatus("still converting: wait for the current batch to finish");
    return;
  }
  try {
    if (fetchUrlButton) fetchUrlButton.disabled = true;
    const files = await fetchRemoteUrl(remoteUrlInput.value);
    if (fetchUrlButton) fetchUrlButton.disabled = false;
    await run(files);
  } catch (error) {
    if (fetchUrlButton) fetchUrlButton.disabled = false;
    setStatus(`could not fetch remote input: ${error.message}`);
  }
}

if (fetchUrlButton) {
  fetchUrlButton.addEventListener("click", handleRemoteFetch);
}
if (remoteUrlInput) {
  remoteUrlInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      handleRemoteFetch();
    }
  });
}

// ---------------------------------------------------------------------------
// Theme (delegated to shared DevShedTheme)
// ---------------------------------------------------------------------------

const themeToggle = document.getElementById("theme-toggle");
if (themeToggle) {
  themeToggle.addEventListener("click", () => {
    if (window.DevShedTheme) window.DevShedTheme.toggleTheme();
  });
}
