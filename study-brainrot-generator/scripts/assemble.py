#!/usr/bin/env python3
"""audio + word timings + background series -> captioned vertical MP4s.

Emits one MP4 per ~MAX_VIDEO_SECONDS of content so a long script becomes several
short-form videos rather than one over-long one.
"""
import concurrent.futures
import glob
import json
import math
import os
import random
import re
import subprocess
import sys

BACKGROUND_DIR = "assets"
BUILD_DIR = "build"
AUDIO_DIR = f"{BUILD_DIR}/audio"
SEGMENTS_DIR = f"{BUILD_DIR}/segments"

WORDS_PER_LINE = 3
FPS = 30
CRF = "23"
def _env_int(name, default, minimum=1):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name, default, minimum=0.1):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) and val >= minimum else default
    except ValueError:
        return default


FFMPEG_PRESET = (os.environ.get("FFMPEG_PRESET") or "veryfast").strip()
ASSEMBLE_WORKERS = _env_int("ASSEMBLE_WORKERS", min(4, os.cpu_count() or 1))

# Short-form target. A chunk is never split across videos.
# `or` not a default arg: an unset GitHub Actions variable expands to an empty string.
MAX_VIDEO_SECONDS = _env_float("MAX_VIDEO_SECONDS", 55.0)
FFMPEG_TIMEOUT = _env_int("FFMPEG_TIMEOUT", 300)

# Silence padded around each chunk so segments don't cut abruptly.
LEAD_IN = 0.25
TAIL = 0.35

CAPTION_STYLES = {
    "bold": (
        "Style: Default,DejaVu Sans,78,&H0000E5FF,&H00FFFFFF,&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,6,3,2,60,60,320,1"
    ),
    "minimal": (
        "Style: Default,DejaVu Sans,52,&H00FFFFFF,&H00B0B0B0,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,3,1,2,60,60,160,1"
    ),
}


def get_ass_header(caption_style=None):
    """Return the ASS script header for the requested CAPTION_STYLE preset."""
    style_name = (
        caption_style if caption_style is not None else os.environ.get("CAPTION_STYLE") or "bold"
    ).strip().lower()
    if style_name not in CAPTION_STYLES:
        raise ValueError(
            f"Unknown CAPTION_STYLE={style_name!r}; expected one of {sorted(CAPTION_STYLES)}"
        )
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"{CAPTION_STYLES[style_name]}\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def run(cmd, timeout=FFMPEG_TIMEOUT):
    try:
        result = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"command timed out after {timeout}s: {' '.join(cmd)}") from exc
    if result.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{result.stderr}")
    return result.stdout


def get_duration(path):
    out = run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", path,
        ],
        timeout=30,
    )
    raw = out.strip()
    try:
        duration = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"ffprobe returned invalid duration {raw!r} for {path}") from exc
    if duration <= 0:
        raise RuntimeError(f"ffprobe returned non-positive duration {duration} for {path}")
    return duration


def background_groups():
    """Group clips into series by filename prefix.

    part_00..part_18 form one continuous series, partty_00..partty_07 another,
    and bare-numeric files (1.mp4, 2.mp4) are each standalone.
    """
    candidates = glob.glob(f"{BACKGROUND_DIR}/*.mp4")
    if not candidates:
        print(f"ERROR: no background loop videos found in {BACKGROUND_DIR}/", file=sys.stderr)
        sys.exit(1)

    groups = {}
    for path in candidates:
        stem = os.path.splitext(os.path.basename(path))[0]
        m = re.match(r"^(.*?)[_-]?(\d+)$", stem)
        if m and m.group(1):
            name, order = m.group(1), int(m.group(2))
        else:
            name, order = stem, 0
        groups.setdefault(name, []).append((order, path))

    return {name: [p for _, p in sorted(items)] for name, items in groups.items()}


def pick_series():
    groups = background_groups()
    forced = os.environ.get("BACKGROUND_GROUP")
    if forced:
        if forced not in groups:
            print(
                f"ERROR: BACKGROUND_GROUP='{forced}' not found. Available: {sorted(groups)}",
                file=sys.stderr,
            )
            sys.exit(1)
        name = forced
    else:
        name = random.choice(sorted(groups))

    playlist = groups[name]
    print(f"[assemble] background series '{name}': {len(playlist)} clip(s), played in order")
    return playlist


def ass_timestamp(seconds):
    cs = max(0, round(seconds * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def ass_escape(text):
    """Strip the characters libass reads as markup so a word renders literally."""
    return (
        text.replace("\\", "")
        .replace("{", "")
        .replace("}", "")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def build_ass(boundaries, path, offset=0.0, caption_style=None):
    """Word-level karaoke captions: each word fills in as it is spoken.

    \\k durations run back to back from the line's Start time, so the pauses
    between words have to be paid for explicitly — otherwise the highlight runs
    ahead of the voice and the drift compounds across the line. The gap before
    each word is charged to the space that precedes it.
    """
    lines = [get_ass_header(caption_style)]
    for i in range(0, len(boundaries), WORDS_PER_LINE):
        group = boundaries[i:i + WORDS_PER_LINE]
        start = group[0]["offset_s"] + offset
        end = group[-1]["offset_s"] + group[-1]["duration_s"] + offset
        parts = []
        cursor = group[0]["offset_s"]
        for j, w in enumerate(group):
            gap = max(round((w["offset_s"] - cursor) * 100), 0)
            k = max(round(w["duration_s"] * 100), 1)
            text = ass_escape(w["text"])
            if j == 0:
                parts.append(f"{{\\k{k}}}{text}")
            else:
                parts.append(f"{{\\k{gap}}} {{\\k{k}}}{text}")
            cursor = w["offset_s"] + w["duration_s"]
        lines.append(
            f"Dialogue: 0,{ass_timestamp(start)},{ass_timestamp(end)},Default,,0,0,0,,"
            + "".join(parts)
        )
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ffmpeg_filter_escape(path):
    """Escape a filesystem path for use inside an FFmpeg filter option."""
    s = path.replace("\\", "/")
    for ch in (":", "'", "[", "]", ",", ";"):
        s = s.replace(ch, f"\\{ch}")
    return s


def write_concat_list(paths, list_path):
    with open(list_path, "w", encoding="utf-8") as f:
        for p in paths:
            escaped = os.path.abspath(p).replace("\\", "/").replace("'", r"'\''")
            f.write(f"file '{escaped}'\n")
    return list_path


def rotated_list(playlist, durations, seek, list_path):
    """Build a concat list starting at the clip containing `seek`.

    Input-side -ss is unreliable on the concat demuxer (it silently yields zero or
    too few video frames), so the offset is applied with the trim filter instead.
    Rotating the list first keeps the decode bounded to one clip rather than
    decoding the whole series up to the offset.
    """
    remaining = seek
    start_idx = 0
    for i, path in enumerate(playlist):
        if remaining < durations[path]:
            start_idx = i
            break
        remaining -= durations[path]
    else:
        remaining = 0.0

    rotated = playlist[start_idx:] + playlist[:start_idx]
    write_concat_list(rotated, list_path)
    return list_path, remaining


def make_segment(index, audio_path, boundaries_path, bg_list, out_path, trim=0.0, duration=None):
    if duration is None:
        speech = get_duration(audio_path)
        duration = speech + LEAD_IN + TAIL

    with open(boundaries_path, encoding="utf-8") as f:
        boundaries = json.load(f)
    if not boundaries:
        raise RuntimeError(f"chunk {index} has no word timings — captions would be missing.")

    ass_path = f"{SEGMENTS_DIR}/chunk_{index:02d}.ass"
    build_ass(boundaries, ass_path, offset=LEAD_IN)

    ass_filter = ffmpeg_filter_escape(ass_path)
    vf = (
        f"trim=start={trim:.3f},setpts=PTS-STARTPTS,"
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920,ass='{ass_filter}'"
    )
    af = (
        f"adelay={int(LEAD_IN * 1000)}:all=1,"
        f"apad=pad_dur={TAIL},"
        "loudnorm=I=-16:TP=-1.5:LRA=11"
    )

    run([
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0",
        "-stream_loop", "-1",
        "-i", bg_list,
        "-i", audio_path,
        "-vf", vf,
        "-af", af,
        "-map", "0:v:0", "-map", "1:a:0",
        "-t", f"{duration:.3f}",
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", FFMPEG_PRESET, "-crf", CRF,
        "-c:a", "aac", "-ar", "24000", "-ac", "1",
        "-pix_fmt", "yuv420p",
        out_path,
    ])
    return duration


def render_segments_parallel(jobs, max_workers=None):
    """Render prepared segment jobs in parallel using a thread pool."""
    if not jobs:
        return []
    workers = max(1, min(len(jobs), int(max_workers or ASSEMBLE_WORKERS)))
    if workers == 1:
        return [make_segment(**job) for job in jobs]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(make_segment, **job) for job in jobs]
        return [future.result() for future in futures]


def concat_segments(segment_paths, out_path):
    list_path = f"{BUILD_DIR}/concat_{os.path.basename(out_path)}.txt"
    write_concat_list(segment_paths, list_path)
    run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", list_path, "-c", "copy", out_path,
    ])


def plan_videos(durations):
    """Pack chunks into videos of at most MAX_VIDEO_SECONDS. Never splits a chunk."""
    videos, current, total = [], [], 0.0
    for i, d in enumerate(durations):
        if current and total + d > MAX_VIDEO_SECONDS:
            videos.append(current)
            current, total = [], 0.0
        current.append(i)
        total += d
    if current:
        videos.append(current)
    return videos


def main():
    try:
        get_ass_header()
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    with open(f"{BUILD_DIR}/script.json", encoding="utf-8") as f:
        data = json.load(f)
    n_chunks = len(data["chunks"])
    if n_chunks == 0:
        print("ERROR: script.json contains zero chunks", file=sys.stderr)
        sys.exit(1)

    playlist = pick_series()
    os.makedirs(SEGMENTS_DIR, exist_ok=True)

    clip_durations = {p: get_duration(p) for p in playlist}
    series_duration = sum(clip_durations.values())
    if series_duration <= 0:
        print("ERROR: background series has zero total duration", file=sys.stderr)
        sys.exit(1)
    print(f"[assemble] series timeline: {series_duration:.0f}s total")

    audio_paths = []
    boundaries_paths = []
    segment_paths = []
    for i in range(n_chunks):
        audio_path = f"{AUDIO_DIR}/chunk_{i:02d}.mp3"
        boundaries_path = f"{AUDIO_DIR}/chunk_{i:02d}.json"
        out_path = f"{SEGMENTS_DIR}/chunk_{i:02d}.mp4"
        if not os.path.exists(audio_path):
            print(f"ERROR: missing audio file {audio_path}", file=sys.stderr)
            sys.exit(1)
        if not os.path.exists(boundaries_path):
            print(f"ERROR: missing boundaries file {boundaries_path}", file=sys.stderr)
            sys.exit(1)
        audio_paths.append(audio_path)
        boundaries_paths.append(boundaries_path)
        segment_paths.append(out_path)

    planned_durations = [get_duration(p) + LEAD_IN + TAIL for p in audio_paths]

    seek = 0.0
    jobs = []
    for i in range(n_chunks):
        bg_list, trim = rotated_list(
            playlist, clip_durations, seek, f"{BUILD_DIR}/bg_{i:02d}.txt"
        )
        print(f"[assemble] segment {i + 1}/{n_chunks}: series @ {seek:.1f}s")
        jobs.append({
            "index": i,
            "audio_path": audio_paths[i],
            "boundaries_path": boundaries_paths[i],
            "bg_list": bg_list,
            "out_path": segment_paths[i],
            "trim": trim,
            "duration": planned_durations[i],
        })
        seek = (seek + planned_durations[i]) % series_duration

    print(
        f"[assemble] rendering {n_chunks} segment(s) with {ASSEMBLE_WORKERS} worker(s) "
        f"(preset={FFMPEG_PRESET})"
    )
    segment_durations = render_segments_parallel(jobs, max_workers=ASSEMBLE_WORKERS)

    videos = plan_videos(segment_durations)
    print(f"[assemble] packing {n_chunks} chunks into {len(videos)} video(s)")

    outputs = []
    concat_jobs = []
    for n, indices in enumerate(videos, 1):
        out_path = f"{BUILD_DIR}/output_{n:02d}.mp4"
        length = sum(segment_durations[i] for i in indices)
        print(f"[assemble] video {n}: chunks {indices[0] + 1}-{indices[-1] + 1}, {length:.0f}s")
        concat_jobs.append(([segment_paths[i] for i in indices], out_path))
        outputs.append(out_path)

    concat_workers = max(1, min(len(concat_jobs), ASSEMBLE_WORKERS))
    if concat_workers == 1:
        for segs, out_path in concat_jobs:
            concat_segments(segs, out_path)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=concat_workers) as pool:
            futures = [pool.submit(concat_segments, segs, out_path) for segs, out_path in concat_jobs]
            for future in futures:
                future.result()

    print(f"[assemble] wrote {len(outputs)} file(s): {', '.join(outputs)}")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
