#!/usr/bin/env python3
"""script.json -> numbered TTS audio files + word-boundary timing JSON (edge-tts, no key)."""
import asyncio
import contextlib
import json
import os
import sys
import tempfile
import traceback

import edge_tts

# NOTE: the newer conversational voices (Andrew, Ava, Emma, Brian) do NOT emit
# WordBoundary metadata, so captions cannot be timed from them. Classic neural
# voices (Christopher, Guy, Aria, Jenny, Eric) do.
VOICE = os.environ.get("TTS_VOICE") or "en-US-ChristopherNeural"
RATE = os.environ.get("TTS_RATE") or "+15%"   # brainrot pacing
MAX_ATTEMPTS = 3


def _parse_timeout():
    raw = (os.environ.get("TTS_TIMEOUT") or "90").strip()
    try:
        val = int(raw)
    except ValueError as e:
        raise ValueError(f"TTS_TIMEOUT must be a positive integer, got {raw!r}") from e
    if val <= 0:
        raise ValueError(f"TTS_TIMEOUT must be positive, got {val}")
    return val


CHUNK_TIMEOUT = _parse_timeout()


async def audio_duration(path):
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        path,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"ffprobe timed out on {path}") from None
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {stderr.decode(errors='replace').strip()}")
    raw = stdout.decode(errors="replace").strip()
    try:
        duration = float(raw)
    except ValueError as e:
        raise RuntimeError(f"ffprobe returned invalid duration {raw!r} for {path}") from e
    if duration <= 0:
        raise RuntimeError(f"ffprobe returned non-positive duration {duration} for {path}")
    return duration


def estimate_boundaries(text, duration):
    """Fallback timings when the voice emits no WordBoundary events.

    Distributes the real audio duration across words in proportion to their
    length. Less accurate than real boundaries but keeps captions usable.
    """
    words = text.split()
    if not words:
        return []
    weights = [len(w) + 1 for w in words]
    total = sum(weights)
    boundaries = []
    cursor = 0.0
    for word, weight in zip(words, weights):
        span = duration * (weight / total)
        boundaries.append({"text": word, "offset_s": cursor, "duration_s": span})
        cursor += span
    return boundaries


def _write_temp(target_path, data):
    parent = os.path.dirname(target_path) or "."
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp_", suffix=os.path.splitext(target_path)[1])
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise
    return tmp_path


def _write_bytes_atomic(path, data):
    tmp_path = _write_temp(path, data)
    try:
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def _load_script(path="build/script.json"):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


async def synth_chunk(text, audio_path, boundaries_path):
    communicate = edge_tts.Communicate(text, VOICE, rate=RATE, boundary="WordBoundary")
    boundaries = []
    audio_buf = bytearray()
    async for event in communicate.stream():
        if event["type"] == "audio":
            audio_buf.extend(event["data"])
        elif event["type"] == "WordBoundary":
            boundaries.append(
                {
                    "text": event["text"],
                    "offset_s": event["offset"] / 10_000_000,
                    "duration_s": event["duration"] / 10_000_000,
                }
            )
    audio_bytes = len(audio_buf)
    if audio_bytes == 0:
        raise RuntimeError("edge-tts returned no audio data")

    tmp_audio_path = await asyncio.to_thread(_write_temp, audio_path, bytes(audio_buf))
    try:
        estimated = False
        if not boundaries:
            duration = await audio_duration(tmp_audio_path)
            boundaries = estimate_boundaries(text, duration)
            estimated = True

        await asyncio.to_thread(
            _write_bytes_atomic,
            boundaries_path,
            json.dumps(boundaries, indent=2).encode("utf-8"),
        )
        await asyncio.to_thread(os.replace, tmp_audio_path, audio_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_audio_path)
        raise
    return len(boundaries), audio_bytes, estimated


async def synth_with_retry(i, text, audio_path, boundaries_path):
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return await asyncio.wait_for(
                synth_chunk(text, audio_path, boundaries_path), timeout=CHUNK_TIMEOUT
            )
        except TimeoutError:
            print(
                f"[voice_gen] chunk {i}: timed out after {CHUNK_TIMEOUT}s "
                f"(attempt {attempt}/{MAX_ATTEMPTS})",
                file=sys.stderr,
                flush=True,
            )
        except Exception as e:  # noqa: BLE001 — retry any transient TTS/probe error
            print(
                f"[voice_gen] chunk {i}: {type(e).__name__}: {e} "
                f"(attempt {attempt}/{MAX_ATTEMPTS})",
                file=sys.stderr,
                flush=True,
            )
        if attempt < MAX_ATTEMPTS:
            await asyncio.sleep(3 * attempt)
    raise RuntimeError(f"chunk {i}: TTS failed after {MAX_ATTEMPTS} attempts")


MAX_CONCURRENCY = 3


async def _synth_bounded(sem, i, text, audio_path, boundaries_path):
    async with sem:
        return await synth_with_retry(i, text, audio_path, boundaries_path)


async def main_async():
    print(
        f"[voice_gen] starting, edge-tts {getattr(edge_tts, '__version__', 'unknown')}, "
        f"voice={VOICE}, rate={RATE}",
        flush=True,
    )

    data = await asyncio.to_thread(_load_script)

    chunks = data["chunks"]
    os.makedirs("build/audio", exist_ok=True)
    print(f"[voice_gen] {len(chunks)} chunks to synthesize", flush=True)

    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    tasks = []
    for i, chunk in enumerate(chunks):
        text = chunk["text"]
        audio_path = f"build/audio/chunk_{i:02d}.mp3"
        boundaries_path = f"build/audio/chunk_{i:02d}.json"
        print(f"[voice_gen] chunk {i + 1}/{len(chunks)}: {len(text.split())} words...", flush=True)
        tasks.append(_synth_bounded(sem, i, text, audio_path, boundaries_path))

    results = await asyncio.gather(*tasks)
    for i, (n_words, n_bytes, estimated) in enumerate(results):
        if n_words == 0:
            print(f"ERROR: chunk {i} yielded no timings at all", file=sys.stderr, flush=True)
            sys.exit(1)
        source = "estimated" if estimated else "from voice"
        print(f"[voice_gen]   chunk {i + 1} ok: {n_bytes} bytes, {n_words} word timings ({source})", flush=True)
        if estimated and i == 0:
            print(
                f"[voice_gen] NOTE: voice '{VOICE}' emits no WordBoundary events; "
                f"caption timings are estimated. Use a classic voice "
                f"(en-US-ChristopherNeural, en-US-GuyNeural, en-US-AriaNeural) for exact timing.",
                flush=True,
            )

    print(f"[voice_gen] wrote {len(chunks)} audio files to build/audio/", flush=True)


def main():
    try:
        asyncio.run(main_async())
    except Exception:  # noqa: BLE001 — print traceback and exit non-zero on top-level failure
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)


if __name__ == "__main__":
    main()
