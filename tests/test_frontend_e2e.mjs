import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");

function readRel(relPath) {
  return fs.readFileSync(path.join(ROOT, relPath), "utf8");
}

function extractInlineScripts(html) {
  const scripts = [];
  const regex = /<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi;
  let match;
  while ((match = regex.exec(html)) !== null) {
    if (match[1].trim()) scripts.push(match[1]);
  }
  return scripts;
}

test("all inline <script> blocks compile cleanly with vm.Script", () => {
  const htmlFiles = [
    "index.html",
    "browser-pdf-tools/index.html",
    "doc2md-action/site/index.html",
    "self-healing-deployment/dashboard/index.html",
    "panels/multicloud.html",
    "panels/brainrot.html",
    "panels/minecraft.html",
    "panels/ci-cost.html",
  ];
  for (const file of htmlFiles) {
    const html = readRel(file);
    const scripts = extractInlineScripts(html);
    assert.ok(scripts.length > 0, `Expected inline scripts in ${file}`);
    scripts.forEach((code, idx) => {
      assert.doesNotThrow(
        () => new vm.Script(code, { filename: `${file}#inline-${idx}` }),
        `Syntax error in ${file} inline script #${idx}`
      );
    });
  }
});

test("browser-pdf-tools/app.js has bulletproof downloads, worker fallback, and double-click guard", () => {
  const code = readRel("browser-pdf-tools/app.js");
  assert.doesNotThrow(() => new vm.Script(code, { filename: "browser-pdf-tools/app.js" }));

  // Native <a download> in index.html + direct href/download assignment in showResult
  const html = readRel("browser-pdf-tools/index.html");
  assert.match(html, /<a[^>]*id="downloadBtn"[^>]*download/);
  assert.match(code, /dl\.href\s*=\s*url/);
  assert.match(code, /dl\.download\s*=\s*filename/);
  assert.match(code, /setTimeout\(\(\)\s*=>\s*URL\.revokeObjectURL/);

  // PDF.js worker fallback
  assert.match(code, /function openPdfJsDoc\(bytes\)/);
  assert.match(code, /disableWorker:\s*true/);

  // Double-click guard on processBtn
  assert.match(code, /processBtn\.disabled\s*=\s*true/);
  assert.match(code, /processBtn\.disabled\s*=\s*false/);

  // Error screen recovery in handleFiles
  assert.match(code, /catch\(err\)\{\s*showScreen\('screen-upload'\)/);
});

test("doc2md-action/site/app.js has bulletproof saveBlob, worker fallback, and edge content-type guard", () => {
  const code = readRel("doc2md-action/site/app.js");
  assert.match(code, /document\.body\.appendChild\(link\)/);
  assert.match(code, /link\.rel\s*=\s*"noopener"/);
  assert.match(code, /setTimeout\(\(\)\s*=>\s*URL\.revokeObjectURL\(url\),\s*60_000\)/);
  assert.match(code, /disableWorker:\s*true/);
  assert.match(code, /!\/text\\\/html\/i\.test\(contentType\)/);
});

test("self-healing-deployment/dashboard/index.html has no duplicate sim listeners", () => {
  const html = readRel("self-healing-deployment/dashboard/index.html");
  const simHealthyMatches = html.match(/getElementById\("simHealthyBtn"\)\.addEventListener/g) || [];
  assert.equal(simHealthyMatches.length, 1, "simHealthyBtn should only be bound once");
  assert.match(html, /!\/application\\\/json\/i\.test\(edgeCt\)/);
});

test("panels/ci-cost.html and panels/minecraft.html delay revokeObjectURL and sync DAG", () => {
  const ciCost = readRel("panels/ci-cost.html");
  assert.match(ciCost, /setTimeout\(\(\)\s*=>\s*URL\.revokeObjectURL\(url\),\s*5000\)/);
  assert.match(ciCost, /renderWorkflowDag\(wfInput\.value \|\| ""\)/);
  assert.match(ciCost, /const svgNs = "http:\/\/www\.w3\.org\/2000\/svg"/);
  assert.match(ciCost, /createElementNS\(svgNs,/);
  assert.doesNotMatch(ciCost, /roiBadgePreviewEl\.innerHTML\s*=\s*buildRoiBadgeSvg/);

  const mc = readRel("panels/minecraft.html");
  assert.match(mc, /setTimeout\(\(\)\s*=>\s*URL\.revokeObjectURL\(url\),\s*5000\)/);
});

test("doc2md-action/site/app.js guards CDN globals and self-healing allowlists status class", () => {
  const doc2md = readRel("doc2md-action/site/app.js");
  assert.match(doc2md, /typeof XLSX === "undefined"/);
  assert.match(doc2md, /typeof JSZip === "undefined"/);
  assert.match(doc2md, /typeof mammoth === "undefined"/);

  const shd = readRel("self-healing-deployment/dashboard/index.html");
  assert.match(shd, /const statusClass = \["success", "rollback", "failed"\]\.includes\(status\) \? status : "unknown"/);
});

test("cloudflare/_headers CSP permits blob workers, blob frame downloads, and same-origin framing", () => {
  const headers = readRel("cloudflare/_headers");
  assert.match(headers, /worker-src[^;\n]*blob:/);
  // Blob workers need worker-src only; blob: in script-src would allow injected blob scripts.
  assert.doesNotMatch(headers, /script-src[^;\n]*blob:/);
  assert.match(headers, /frame-src[^;\n]*blob:/);
  assert.match(headers, /frame-ancestors\s+'self'/);
});

test("UX & a11y: contrast, CSS vars, standalone theme toggle, focus, touch targets, and non-blocking PDF dialog", () => {
  const doc2mdCss = readRel("doc2md-action/site/style.css");
  assert.doesNotMatch(doc2mdCss, /\.fit-badge\.fit-tight\s*\{[^}]*(?:^|[\s;])color:\s*var\(--c-signal\)/);
  assert.match(doc2mdCss, /\.nav-toggle\s*\{[^}]*min-height:\s*2\.75rem/);

  const ciCost = readRel("panels/ci-cost.html");
  assert.doesNotMatch(ciCost, /\.sev-med\s*\{[^}]*(?:^|[\s;])color:\s*var\(--c-signal\)/);
  assert.doesNotMatch(ciCost, /var\(--c-ink\)/);

  const shd = readRel("self-healing-deployment/dashboard/index.html");
  assert.doesNotMatch(shd, /var\(--c-accent/);
  assert.match(shd, /id="theme-toggle"/);
  assert.match(shd, /getElementById\("theme-toggle"\)\?\.addEventListener/);
  assert.match(shd, /\.filter-pill\s*\{[^}]*min-height:\s*2\.75rem/);

  const themeCss = readRel("shared/devshed-theme.css");
  assert.match(themeCss, /\.cmd-search:focus-visible\s*\{/);
  assert.match(themeCss, /\.ds-toast-close\s*\{[^}]*min-height:\s*2\.75rem/);

  const shellHtml = readRel("index.html");
  assert.match(shellHtml, /aria-expanded="false"/);
  assert.match(shellHtml, /cmdSearch\.setAttribute\("aria-expanded"/);
  assert.match(shellHtml, /\.recent-pill\s*\{[^}]*min-height:\s*2\.75rem/);

  const multicloud = readRel("panels/multicloud.html");
  assert.match(multicloud, /\.config-tab\s*\{[^}]*min-height:\s*2\.75rem/);

  const pdfCss = readRel("browser-pdf-tools/style.css");
  assert.match(pdfCss, /\.btn\.small\s*\{[^}]*min-height:\s*2\.75rem/);

  const pdfHtml = readRel("browser-pdf-tools/index.html");
  assert.match(pdfHtml, /<dialog id="inputDialog"/);

  const pdfJs = readRel("browser-pdf-tools/app.js");
  // prompt() allowed only as the no-<dialog> fallback.
  assert.equal((pdfJs.match(/\bprompt\(/g) || []).length, 1);
  assert.match(pdfJs, /typeof dlg\.showModal !== 'function'\)[\s\S]{0,200}window\.prompt\(/);
  assert.doesNotMatch(pdfJs, /\b(confirm|alert)\(/);
  assert.match(pdfJs, /await enterWorkspace\(\);[\s\S]{0,200}backendCfgBtn/);

  assert.match(themeCss, /\.cmd-close\s*\{[^}]*min-width:\s*2\.75rem[^}]*min-height:\s*2\.75rem/);
  assert.doesNotMatch(readRel("panels/ci-cost.html"), /\.sev-med\s*\{[^}]*border:[^;]*--c-signal\)/);
  assert.match(pdfJs, /function openTextInputDialog\(/);
});
