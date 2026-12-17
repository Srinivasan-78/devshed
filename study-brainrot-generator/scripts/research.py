#!/usr/bin/env python3
"""topic or local file -> grounding text (Wikipedia REST API or local .md/.txt)."""
import argparse
import os
import re
import sys
import time

import requests

WIKI_API_URL = "https://en.wikipedia.org/w/api.php"
MAX_RESEARCH_CHARS = 15000  # bound LLM input size
CHAR_BUDGET = MAX_RESEARCH_CHARS
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0

SESSION = requests.Session()
SESSION.headers.update(
    {"User-Agent": "StudyBrainrotGenerator/1.0 (personal study project; https://github.com/Srinivasan-78/devshed)"}
)


def wiki_get(params):
    """GET the API and surface an API-level error as a RequestException."""
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = SESSION.get(WIKI_API_URL, params={**params, "format": "json"}, timeout=15)
            r.raise_for_status()
        except (requests.Timeout, requests.ConnectionError) as e:
            last_err = e
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if status != 429 and not (status is not None and 500 <= status < 600):
                raise
            last_err = e
        else:
            try:
                payload = r.json()
            except ValueError as e:
                raise requests.RequestException(f"non-JSON response: {e}") from e
            if "error" in payload:
                info = payload["error"].get("info", payload["error"])
                raise requests.RequestException(f"Wikipedia API error: {info}")
            return payload

        if attempt < MAX_RETRIES:
            time.sleep(RETRY_BASE_DELAY * (2 ** (attempt - 1)))
    raise last_err


def wiki_search(topic, limit=3):
    # Over-fetch: disambiguation hits are dropped below and would otherwise
    # leave the script grounded on fewer articles than asked for.
    payload = wiki_get(
        {
            "action": "query",
            "list": "search",
            "srsearch": topic,
            "srlimit": limit + 2,
        }
    )
    results = payload.get("query", {}).get("search", [])
    titles = [
        item["title"]
        for item in results
        if item.get("title") and "(disambiguation)" not in item["title"]
    ]
    return titles[:limit]


def wiki_extract(title):
    # exlimit is fixed at 1: the API only allows batching extracts when they are
    # truncated to the intro, and the full article text is what grounds the script.
    payload = wiki_get(
        {
            "action": "query",
            "prop": "extracts",
            "explaintext": 1,
            "exsectionformat": "plain",
            "redirects": 1,
            "titles": title,
        }
    )
    pages = payload.get("query", {}).get("pages", {})
    if not pages:
        return ""
    page = next(iter(pages.values()))
    if "missing" in page:
        return ""
    return page.get("extract", "")


def pack(chunks, budget):
    """Trim sources to fit `budget` without letting the first one eat it all.

    Truncating the joined text would drop later sources entirely whenever the
    lead article is long, so each source gets an equal share and whatever the
    short ones don't use is handed back to the long ones.
    """
    budget = max(budget, 0)
    if not chunks or budget <= 0:
        return []
    remaining = budget
    packed = [None] * len(chunks)
    # Shortest first, so every source it fits releases its unused share.
    for rank, (i, text) in enumerate(sorted(enumerate(chunks), key=lambda t: len(t[1]))):
        share = remaining // (len(chunks) - rank)
        packed[i] = text[:share]
        remaining -= len(packed[i])
    return [t for t in packed if t]


def _coalesce(blocks, max_chunks=20):
    """Merge adjacent blocks when there are many so separators don't eat the budget."""
    if len(blocks) <= max_chunks:
        return blocks
    group_size = (len(blocks) + max_chunks - 1) // max_chunks
    return [
        "\n\n".join(blocks[i:i + group_size])
        for i in range(0, len(blocks), group_size)
    ]


def pack_local_file(path, budget=CHAR_BUDGET):
    """Read a local .md/.txt file and pack its sections within `budget`."""
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    if not text:
        raise ValueError(f"input file '{path}' is empty")

    sections = [s.strip() for s in re.split(r"(?m)^(?=#{1,6}\s)", text) if s.strip()]
    if len(sections) <= 1:
        sections = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks = _coalesce(sections)

    sep = "\n\n"
    usable = budget - len(sep) * max(len(chunks) - 1, 0)
    packed = pack(chunks, usable)
    return sep.join(packed), len(packed)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Fetch Wikipedia or pack a local file for script_gen.")
    parser.add_argument("topic", nargs="?", default="", help="Topic to search on Wikipedia")
    parser.add_argument("--input-file", dest="input_file", default="", help="Local .md or .txt file to pack")
    return parser.parse_args(argv)


def main():
    args = parse_args()
    input_file = (args.input_file or os.environ.get("INPUT_FILE") or "").strip()

    if input_file:
        print(f"[research] reading local file: {input_file}")
        try:
            combined, source_count = pack_local_file(input_file)
        except (OSError, ValueError) as e:
            print(f"ERROR: failed to read INPUT_FILE '{input_file}': {e}", file=sys.stderr)
            sys.exit(1)

        os.makedirs("build", exist_ok=True)
        with open("build/research.txt", "w", encoding="utf-8") as f:
            f.write(combined)
        print(f"[research] wrote build/research.txt ({len(combined)} chars, {source_count} sections)")
        return

    raw_topic = os.environ.get("TOPIC") or args.topic
    topic = raw_topic.strip()
    if not topic:
        print("ERROR: no topic provided (set TOPIC, INPUT_FILE, or pass as arg)", file=sys.stderr)
        sys.exit(1)

    print(f"[research] searching Wikipedia for: {topic}")
    try:
        titles = wiki_search(topic)
    except requests.RequestException as e:
        print(f"ERROR: Wikipedia search failed: {e}", file=sys.stderr)
        sys.exit(1)

    if not titles:
        print(f"ERROR: no Wikipedia results for '{topic}'", file=sys.stderr)
        sys.exit(1)

    chunks = []
    seen = set()
    for title in titles:
        try:
            text = wiki_extract(title)
        except requests.RequestException as e:
            print(f"[research] WARNING: failed to fetch '{title}': {e}", file=sys.stderr)
            continue
        if text and text not in seen:
            seen.add(text)
            chunks.append(f"== {title} ==\n{text}")
        time.sleep(0.3)

    if not chunks:
        print("ERROR: fetched zero usable pages", file=sys.stderr)
        sys.exit(1)

    sep = "\n\n"
    budget = MAX_RESEARCH_CHARS - len(sep) * max(len(chunks) - 1, 0)
    packed = pack(chunks, budget)
    combined = sep.join(packed)

    os.makedirs("build", exist_ok=True)
    with open("build/research.txt", "w", encoding="utf-8") as f:
        f.write(combined)

    # `packed`, not `chunks`: a source squeezed to nothing by the budget is dropped.
    print(f"[research] wrote build/research.txt ({len(combined)} chars, {len(packed)} sources)")


if __name__ == "__main__":
    main()
