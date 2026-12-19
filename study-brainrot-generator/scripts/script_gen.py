#!/usr/bin/env python3
"""research text -> JSON of concept chunks, with Gemini -> DeepSeek fallback."""
import json
import os
import sys
import time

BUILD_DIR = "build"
MAX_OUTPUT_TOKENS = 8192  # hard cost cap; roomy because reasoning tokens can count against it

SYSTEM_PROMPT = """You are a study-content scriptwriter for short vertical educational videos.
Given source material on a topic, produce 12 concept chunks that teach the topic
in a punchy, fast-paced "brainrot style" — short sentences, high energy, no fluff.

Each chunk must be 25-35 words: these are spoken aloud at speed, and chunks are packed
into videos of under a minute each, so brevity matters more than completeness.
Chunk 1 must open with a hook that makes someone stop scrolling.

Return ONLY valid JSON, no markdown fences, no commentary, matching this schema exactly:
{
  "topic": "<string>",
  "chunks": [
    {"text": "<25-35 word explanation, spoken style>"}
  ]
}
"""


def build_prompt(topic, research_text):
    return f"Topic: {topic}\n\nSource material:\n{research_text}\n\nProduce the JSON now."


def validate(data):
    if not isinstance(data, dict) or "chunks" not in data:
        raise ValueError("missing 'chunks' key")
    chunks = data["chunks"]
    if not isinstance(chunks, list) or not (6 <= len(chunks) <= 16):
        got = len(chunks) if isinstance(chunks, list) else "non-list"
        raise ValueError(f"expected 6-16 chunks, got {got}")
    for i, c in enumerate(chunks):
        if not isinstance(c, dict) or not isinstance(c.get("text"), str) or not c["text"].strip():
            raise ValueError(f"chunk {i} missing/empty 'text'")
        words = len(c["text"].split())
        if words > 60:
            raise ValueError(f"chunk {i} is {words} words — far over the 25-35 target")
    return data


def strip_fences(s):
    s = s.strip()
    if s.startswith("```"):
        if "\n" in s:
            s = s.split("\n", 1)[1]
        else:
            s = s[3:]
        if s.endswith("```"):
            s = s.rsplit("```", 1)[0]
    return s.strip()


def rank_gemini_models():
    """Return candidate model names, respecting GEMINI_MODEL env override."""
    override = os.environ.get("GEMINI_MODEL")
    if override:
        return [override]
    return ["gemini-3.8-flash", "gemini-3.5-flash-lite"]



def call_gemini(prompt, api_key):
    from google import genai
    from google.genai import errors, types

    try:
        import httpx

        transient_errors = (errors.ServerError, TimeoutError, ConnectionError, OSError, httpx.HTTPError)
    except ImportError:
        transient_errors = (errors.ServerError, TimeoutError, ConnectionError, OSError)

    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=120_000))  # ms
    candidates = rank_gemini_models()
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )

    last_err = None
    for attempt in range(1, 3):
        for model_name in candidates:
            try:
                resp = client.models.generate_content(
                    model=model_name, contents=prompt, config=config
                )
                if not resp.text:
                    last_err = RuntimeError(f"{model_name} returned an empty response")
                    print(f"[script_gen] {model_name}: empty response, trying next model", file=sys.stderr)
                    continue
                print(f"[script_gen] Gemini succeeded with {model_name}")
                return strip_fences(resp.text)
            except errors.ClientError as e:
                code = getattr(e, "code", None) or getattr(e, "status_code", None)
                if code == 429:
                    last_err = e
                    print(f"[script_gen] {model_name}: quota exhausted, trying next model", file=sys.stderr)
                    continue
                if code == 404:
                    last_err = e
                    print(f"[script_gen] {model_name}: not available, trying next model", file=sys.stderr)
                    continue
                raise  # 400/403 are config errors — fail fast
            except transient_errors as e:
                last_err = e
                print(
                    f"[script_gen] {model_name}: transient error ({type(e).__name__}), trying next model",
                    file=sys.stderr,
                )
                continue
        if attempt < 2:
            print(f"[script_gen] all Gemini models exhausted (pass {attempt}/2), waiting 40s", file=sys.stderr)
            time.sleep(40)
    raise last_err


def call_deepseek(prompt, api_key):
    from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError

    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com", timeout=120)

    last_err = None
    for attempt in range(1, 3):
        try:
            resp = client.chat.completions.create(
                model="deepseek-flash",
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                response_format={"type": "json_object"},
                max_tokens=MAX_OUTPUT_TOKENS,
            )
            content = resp.choices[0].message.content if resp.choices else None
            if not content:
                last_err = RuntimeError("DeepSeek returned an empty response")
                print(f"[script_gen] DeepSeek empty response (attempt {attempt}/2)", file=sys.stderr)
                if attempt < 2:
                    time.sleep(5)
                continue
            return strip_fences(content)
        except (RateLimitError, APITimeoutError, APIConnectionError) as e:
            last_err = e
            print(f"[script_gen] DeepSeek transient error (attempt {attempt}/2): {e}", file=sys.stderr)
            if attempt < 2:
                time.sleep(5)
        except APIStatusError as e:
            if e.status_code == 402:
                raise RuntimeError(
                    "DeepSeek returned 402 Insufficient Balance — the account has no credit. "
                    "Top it up at platform.deepseek.com or unset DEEPSEEK_API_KEY."
                ) from e
            if 500 <= e.status_code < 600:
                last_err = e
                print(f"[script_gen] DeepSeek server error {e.status_code} (attempt {attempt}/2): {e}", file=sys.stderr)
                if attempt < 2:
                    time.sleep(5)
                continue
            raise
    raise last_err


def check_existing():
    """Validate a script.json that was supplied instead of generated."""
    path = f"{BUILD_DIR}/script.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data = validate(data)
    except FileNotFoundError:
        print(f"ERROR: {path} not found", file=sys.stderr)
        sys.exit(1)
    except (json.JSONDecodeError, ValueError) as e:
        print(f"ERROR: supplied script is invalid: {e}", file=sys.stderr)
        sys.exit(1)

    topic = (os.environ.get("TOPIC") or "").strip()
    if topic and not str(data.get("topic") or "").strip():
        data["topic"] = topic
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    words = sum(len(c["text"].split()) for c in data["chunks"])
    print(f"[script_gen] supplied script ok: {len(data['chunks'])} chunks, ~{words} words")


def main():
    if "--check" in sys.argv[1:]:
        check_existing()
        return

    topic = (os.environ.get("TOPIC") or "").strip()
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    deepseek_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()

    if not topic:
        print("ERROR: TOPIC env var not set", file=sys.stderr)
        sys.exit(1)
    if not gemini_key and not deepseek_key:
        print("ERROR: neither GEMINI_API_KEY nor DEEPSEEK_API_KEY set", file=sys.stderr)
        sys.exit(1)

    research_path = f"{BUILD_DIR}/research.txt"
    try:
        with open(research_path, encoding="utf-8") as f:
            research_text = f.read()
    except FileNotFoundError:
        print(f"ERROR: {research_path} not found (run research.py first)", file=sys.stderr)
        sys.exit(1)

    prompt = build_prompt(topic, research_text)

    raw = None
    provider_used = None

    if gemini_key:
        try:
            print("[script_gen] trying Gemini...")
            raw = call_gemini(prompt, gemini_key)
            provider_used = "gemini"
        except Exception as e:  # noqa: BLE001 — fall back to DeepSeek on any Gemini failure
            print(f"[script_gen] Gemini failed after retries, falling back to DeepSeek: {e}", file=sys.stderr)

    if raw is None:
        if not deepseek_key:
            print("ERROR: Gemini failed and no DEEPSEEK_API_KEY configured for fallback", file=sys.stderr)
            sys.exit(1)
        try:
            print("[script_gen] trying DeepSeek...")
            raw = call_deepseek(prompt, deepseek_key)
            provider_used = "deepseek"
        except Exception as e:  # noqa: BLE001 — surface any provider failure cleanly
            print(f"ERROR: both Gemini and DeepSeek failed. Last error: {e}", file=sys.stderr)
            sys.exit(1)

    try:
        data = json.loads(raw)
        data = validate(data)
    except (json.JSONDecodeError, ValueError) as e:
        print(f"ERROR: {provider_used} returned invalid JSON: {e}\nRaw output:\n{raw}", file=sys.stderr)
        sys.exit(1)

    data.setdefault("topic", topic)

    chunks = data["chunks"]
    with open(f"{BUILD_DIR}/script.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    words = sum(len(c["text"].split()) for c in chunks)
    print(
        f"[script_gen] wrote {BUILD_DIR}/script.json via {provider_used}: "
        f"{len(chunks)} chunks, ~{words} words (~{words / 2.5:.0f}s of speech)"
    )


if __name__ == "__main__":
    main()
