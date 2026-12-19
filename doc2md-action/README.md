# Docs to Markdown

Turn PDFs, Word documents, Excel sheets, PowerPoint decks and scanned images into plain
Markdown text — either automatically on every push (the **GitHub Action**) or by dropping a
file onto a web page (the **browser converter**).

![Documents go in, Markdown comes out](docs/img/pipeline.svg)

## The whole idea in one minute

Imagine you have a big pile of homework: some of it is printed, some of it is a photo of a
whiteboard, some is a spreadsheet. A computer looking at that pile sees *pictures of paper*.
It cannot search it, and an AI assistant cannot read it.

This project is the machine that reads the pile out loud and writes everything down as plain
text. Plain text is the format every program understands — search, `grep`, ChatGPT, Claude,
your editor, all of them.

Three things are worth knowing up front:

1. **Markdown** is just text with a few simple marks. `# Title` means "this is a heading".
   Nothing fancy, no hidden formatting.
2. **OCR** ("optical character recognition") is how a computer reads letters out of a
   *picture*. If a page is a scan, there are no letters inside the file — only pixels — so
   the machine looks at the picture and figures out the words, the way you read a photo of a
   sign.
3. **Tokens** are the little chunks AI tools count when you paste text at them. Fewer tokens
   means cheaper and faster, so this project trims junk like page headers repeated 200 times.

## Two ways to use it

| | GitHub Action | Browser converter |
| --- | --- | --- |
| Where it runs | On GitHub, automatically | In your own browser tab |
| When | Every time you push documents | Whenever you drop a file on the page |
| Good for | Keeping a repo's documents readable, forever | A quick one-off conversion |
| Setup | One small YAML file | None — just open the page |

```mermaid
flowchart LR
    A[Your documents] --> B{How do you want<br/>to convert them?}
    B -->|Automatically, on every push| C[GitHub Action]
    B -->|Right now, by hand| D[Browser page]
    C --> E[Markdown files in the workflow artifact]
    D --> F[Markdown downloaded to your computer]
```

---

# Part 1 — The GitHub Action

## Quick start

Put your documents somewhere in the repo, for example a `docs/` folder. Then create the file
`.github/workflows/convert.yml`:

```yaml
name: Convert documents to Markdown

on:
  push:
    paths:
      - "docs/**"

jobs:
  convert:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: Srinivasan-78/devshed/doc2md-action@vX.Y.Z  # latest release tag, or its commit SHA
        with:
          files: docs/**/*
          merge-into: markdown/context.md

      - uses: actions/upload-artifact@v4
        with:
          name: markdown
          path: markdown/
```

Push it. When the run finishes, open the workflow run on GitHub and download the `markdown`
artifact — that's your documents as text.

That's the whole thing. Everything below is optional.

Pin the [latest release](https://github.com/Srinivasan-78/devshed/releases/latest) tag or, safer still, that tag's full commit SHA. The zip-bomb and OCR budget inputs need a release newer than v0.7.2.
Don't use `@main`: it changes under you.

### What those two settings do

- `files` — which documents to convert. `docs/**/*` means "everything under `docs/`,
  including subfolders". You can list several patterns, one per line.
- `merge-into` — also glue every converted document into one big file. Handy when you want to
  paste the lot into ChatGPT or Claude. Leave it out and you just get one `.md` per document.

## What happens during a run

Think of it as an assembly line. The job installs its tools once, then every document rides
down the belt on its own.

```mermaid
flowchart TD
    S[Push to GitHub] --> P[Install Python 3.12]
    P --> T[Install Tesseract for OCR<br/>and, if old Office files exist, LibreOffice]
    T --> G[Find every file matching 'files']
    G --> L[For each file...]
    L --> C[Convert it to Markdown]
    C --> W[Write markdown/&lt;name&gt;.md]
    W --> M{merge-into set?}
    M -->|yes| J[Also write one combined file]
    M -->|no| N[Skip]
    J --> R[manifest.json + run summary table]
    N --> R
```

The tool install adds a minute or two at the start of the job. It only happens once per run,
not once per file.

## How one document gets read

Different documents need different tricks, so the machine first asks "what kind of thing is
this?" and then picks a route.

```mermaid
flowchart TD
    F[One file] --> K{What kind?}

    K -->|PDF| P1[Pull the text out of each page]
    P1 --> P2{Did that page have<br/>fewer than 'min-chars-per-page'<br/>characters?}
    P2 -->|Yes, it's a scan| P3[Take a picture of the page<br/>at 'ocr-dpi' and read it with OCR]
    P2 -->|No, real text| P4[Keep the text]
    P3 --> OUT
    P4 --> OUT

    K -->|Word, PowerPoint, HTML| D1[Headings, paragraphs and lists<br/>become Markdown] --> OUT
    K -->|Excel, CSV| X1[Each sheet becomes<br/>a Markdown table] --> OUT
    K -->|Photo or screenshot| I1[Read the words in the image<br/>with OCR] --> OUT
    K -->|Old .doc / .xls / .ppt| O1[LibreOffice converts it to the<br/>modern format first, then as above] --> OUT

    OUT[Markdown text] --> CM{compact turned on?}
    CM -->|yes| CL[Drop blank lines and the header/footer<br/>repeated on every page]
    CM -->|no| KEEP[Leave it exactly as read]
    CL --> H[Add the label header, save the .md]
    KEEP --> H
```

On a PDF page, when OCR runs the machine keeps **whichever version has more text** — so if
the page really did have text after all, nothing is lost.

## What it can read

| You have | You get |
| --- | --- |
| PDF | The text of each page. If a page is a scan with no text, it is read with OCR |
| Word, PowerPoint, HTML | Headings, paragraphs and lists as Markdown |
| Excel, CSV | One Markdown table per sheet |
| Old Office files (`.doc`, `.xls`, `.ppt`) | Converted to the modern format first, then as above |
| Photos and screenshots (`.png`, `.jpg`, …) | Any text in the image, read with OCR |

## What a converted file looks like

Every output file starts with a small label block saying where the text came from, so you can
always trace a sentence back to its source document. After the label come the pages.

![Anatomy of a converted Markdown file](docs/img/anatomy.svg)

## All the settings

All optional — the defaults are sensible.

| Setting | Default | What it does |
| --- | --- | --- |
| `files` | every supported file in the repo (see below) | Which documents to convert. Glob patterns, newline or comma separated |
| `output-dir` | `markdown` | Where to put the results |
| `ocr` | `auto` | `auto` reads scans only when a page has no text, `always` reads every page as an image (slow), `off` never does |
| `ocr-lang` | `eng` | Language of the scans. Combine with `+`, e.g. `eng+deu` |
| `ocr-dpi` | `200` | Higher values read small print better but take longer |
| `ocr-total-timeout` | `600` | Most seconds spent on OCR per document; later pages are skipped with a warning. `0` means no limit |
| `min-chars-per-page` | `100` | A PDF page with fewer characters than this is treated as a scan |
| `max-file-mb` | `100` | Files bigger than this are skipped. `0` means no limit |
| `max-uncompressed-mb` | `200` | Zip-based files (`.zip`, `.docx`, `.xlsx`, `.xlsm`, `.pptx`, `.epub`) that would unpack to more than this are skipped, guarding against zip bombs. `0` means no limit |
| `max-zip-members` | `10000` | Zip-based files with more entries than this are skipped. `0` means no limit |
| `compact` | `true` | Strips blank lines and the headers and footers repeated on every page |
| `merge-into` | none | Path for a single combined file |
| `fail-on-error` | `false` | Set to `true` to fail the job when a document can't be read. Only **failed** files count: files skipped by `max-file-mb`, `max-uncompressed-mb` or `max-zip-members`, and files that yield no text, are warnings, not errors |
| `llms-txt` | `false` | Also write `llms.txt` (an index of every document) and `llms-full.txt` (all documents in one file) into `output-dir` |
| `token-budget` | `0` | Approximate token cap for `llms-full.txt`; later documents are cut off. `0` means no limit |

### Which files the default `files` pattern picks up

`**/*.{pdf,docx,doc,xlsx,xlsm,xls,pptx,ppt,png,jpg,jpeg,tif,tiff,bmp,webp,gif,html,htm,xml,json,epub,zip,csv,tsv,txt,md,markdown,rst,log}`

That is every supported file anywhere in the repository, including your own `README.md`,
`.json` configs and `.log` files. `.git`, `node_modules`, `.venv`, `venv` and `__pycache__`
are always skipped, as is the action's own output. To narrow it, set `files` yourself, e.g.
`docs/**/*.pdf` or several lines such as `docs/**/*.docx` and `specs/*.xlsx`.

Files are only read from inside the workspace: a match that is a symlink pointing outside it
is skipped with a warning. To read from elsewhere on purpose, give an absolute pattern or one
containing `..`.

## Things the action tells you afterwards

Use these in later steps as `${{ steps.<id>.outputs.<name> }}`:

`output-dir`, `files-converted`, `files-failed`, `merged-file`, `total-tokens`,
`tokens-saved-pct`, `llms-txt` and `llms-full-txt` (paths to those files when `llms-txt` is
`true`, empty otherwise), and `manifest` — the path to a `manifest.json` listing every
document, its page count, whether OCR was needed, and why any file was skipped.

The same numbers appear as a table in the workflow run summary, so usually you don't need to
wire anything up.

## Good to know

- Runs on `ubuntu-latest`. It installs Tesseract (for OCR, unless `ocr` is `off`) at the start
  of the job. LibreOffice is installed only when the repository contains `.doc`, `.xls` or
  `.ppt` files (or `files` points outside the workspace), which adds a minute or two.
- On Windows or macOS runners the conversion still works, but scans and old Office files are
  skipped with a warning.
- `total-tokens` is an estimate, roughly four characters per token. Close enough for
  budgeting, not a real tokenizer.
- One unreadable document does not stop the run. It is listed as failed and everything else
  still converts.

---

# Part 2 — The browser converter

`site/` is a static web page that does the same conversion **inside your browser tab**. Drop a
document on it and get Markdown back without committing anything to a repository.

![Sketch of the browser converter page](docs/img/site.svg)

## Why nothing gets uploaded

This is the part people usually double-take at, so here it is plainly: there is no server to
send files to. The static host only hands out static files — HTML, CSS and JavaScript. Your
browser reads the dropped file with the File API and does all the work locally, on your own
machine.

```mermaid
flowchart LR
    U[You drop a file] --> B[Browser reads it<br/>with the File API]
    B --> W[Converted in this tab<br/>using a pool of workers]
    W --> D[Markdown handed back<br/>as a download]
    B -.->|never happens| S[(Some server)]
```

## How to use it

1. Open the page.
2. Drop files on it — or a whole **folder**, or a **`.zip`** (unpacked one level) — or use
   **Choose files** / **Choose a folder**.
3. Adjust the options if you want: OCR mode, OCR language, OCR DPI, minimum characters per
   page, compact output. They mean exactly what they mean in the Action.
4. Take the results: **Copy all Markdown**, **Download .zip** (includes `manifest.json`),
   or **Download context.md** (everything merged into one file).

The results table shows, per document: source, kind, pages, whether OCR was used, token count
and status — plus a preview of the text.

## Deploying it

Push to `main`. Cloudflare Pages builds the repository with `scripts/build-site.sh` and serves `site/` at
`https://<project>.pages.dev/devshed/doc2md-action/site/` (settings in the root README).

To try it locally, run `python -m http.server` from the repository root (the page loads
`../../shared/`) and open <http://localhost:8000/doc2md-action/site/>.

## How it differs from the Action

- Legacy `.doc` and `.ppt` are rejected — they need LibreOffice, which cannot run in a
  browser. Use the Action for those. Binary `.xls` is read directly by SheetJS and works here.
- OCR uses tesseract.js. The first OCR run downloads a language model (a few megabytes) and is
  noticeably slower than Tesseract on a runner.
- PDF text, DOCX, PPTX and spreadsheets use pdf.js, mammoth, JSZip and SheetJS, loaded from
  jsDelivr (SheetJS from cdn.sheetjs.com) with pinned versions and `integrity` hashes, so the
  page needs network access on first load.
- Conversions run in a pool sized from `navigator.hardwareConcurrency`, with a matching pool of
  Tesseract workers, and results are held as Blobs so a large batch does not fill the JS heap.
  Folder structure is preserved in the downloaded zip.

---

## Where everything lives

| Path | What it is |
| --- | --- |
| `action.yml` | The Action's inputs, outputs and job steps |
| `src/convert.py` | The converter that runs on the GitHub runner |
| `site/` | The browser converter (`index.html`, `app.js`, `style.css`) |
| `scripts/build-site.sh` (repository root) | Stages `site/` for Cloudflare Pages |
| `docs/img/` | The diagrams in this README |
