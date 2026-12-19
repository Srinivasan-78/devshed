"""Smoke and unit tests for the pipeline scripts.

Import every stage, then exercise the pure helpers and mocked API calls
(no network, no ffmpeg, no LLM keys): source packing, Wikipedia retries,
fenced-JSON stripping, LLM fallback/retries, TTS boundary estimation,
and ASS/video assembly helpers.
"""
import importlib
import json
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import requests
from google.genai import errors as genai_errors
from openai import APIConnectionError, APIStatusError, APITimeoutError

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


@pytest.mark.parametrize("mod", ["research", "script_gen", "voice_gen", "assemble"])
def test_stage_imports(mod):
    importlib.import_module(mod)


def test_pack_stays_within_budget_and_keeps_every_source():
    research = importlib.import_module("research")
    packed = research.pack(["a" * 100, "b" * 10, "c" * 40], 60)
    assert len(packed) == 3
    assert sum(len(p) for p in packed) <= 60


def test_pack_empty_and_non_positive_budget():
    research = importlib.import_module("research")
    assert research.pack([], 100) == []
    assert research.pack(["hello"], 0) == []
    assert research.pack(["hello"], -50) == []


def test_input_file_local_packing_skips_wikipedia(tmp_path, monkeypatch):
    research = importlib.import_module("research")
    notes = tmp_path / "notes.md"
    notes.write_text(
        "# Intro\n\n" + ("alpha " * 300) + "\n\n# Deep Dive\n\n" + ("beta " * 300),
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INPUT_FILE", str(notes))
    monkeypatch.delenv("TOPIC", raising=False)
    monkeypatch.setattr(research.sys, "argv", ["research.py"])
    monkeypatch.setattr(
        research,
        "wiki_search",
        lambda *_a, **_kw: pytest.fail("wiki_search should not be called for INPUT_FILE"),
    )

    research.main()

    out = tmp_path / "build" / "research.txt"
    assert out.exists()
    content = out.read_text(encoding="utf-8")
    assert "# Intro" in content
    assert "# Deep Dive" in content
    assert len(content) <= research.CHAR_BUDGET


def test_input_file_cli_arg_respects_budget(tmp_path, monkeypatch):
    research = importlib.import_module("research")
    notes = tmp_path / "long.txt"
    notes.write_text(("paragraph one " * 800) + "\n\n" + ("paragraph two " * 800), encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("INPUT_FILE", raising=False)
    monkeypatch.setattr(research.sys, "argv", ["research.py", "--input-file", str(notes)])

    research.main()

    content = (tmp_path / "build" / "research.txt").read_text(encoding="utf-8")
    assert len(content) <= research.CHAR_BUDGET
    assert "paragraph one" in content
    assert "paragraph two" in content


def test_wiki_get_retries_on_429_5xx_and_timeout(monkeypatch):
    research = importlib.import_module("research")
    monkeypatch.setattr(research.time, "sleep", lambda _s: None)

    resp_429 = MagicMock(status_code=429)
    resp_429.raise_for_status.side_effect = requests.HTTPError(response=resp_429)

    resp_ok = MagicMock(status_code=200)
    resp_ok.raise_for_status.return_value = None
    resp_ok.json.return_value = {"query": {"search": []}}

    calls = [requests.Timeout("slow"), resp_429, resp_ok]

    def fake_get(_url, **_kwargs):
        item = calls.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(research.SESSION, "get", fake_get)
    assert research.wiki_get({"action": "query"}) == {"query": {"search": []}}
    assert calls == []


def test_wiki_get_fails_fast_on_404(monkeypatch):
    research = importlib.import_module("research")
    sleep_calls = []
    monkeypatch.setattr(research.time, "sleep", sleep_calls.append)

    resp_404 = MagicMock(status_code=404)
    resp_404.raise_for_status.side_effect = requests.HTTPError(response=resp_404)
    monkeypatch.setattr(research.SESSION, "get", lambda *_a, **_kw: resp_404)

    with pytest.raises(requests.HTTPError):
        research.wiki_get({"action": "query"})
    assert sleep_calls == []


def test_strip_fences():
    script_gen = importlib.import_module("script_gen")
    assert script_gen.strip_fences('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert script_gen.strip_fences('```{"a": 1}```') == '{"a": 1}'
    assert script_gen.strip_fences("no fences here") == "no fences here"


def test_validate_accepts_a_well_formed_script():
    script_gen = importlib.import_module("script_gen")
    data = {"chunks": [{"text": f"short lesson number {i} goes here"} for i in range(8)]}
    assert script_gen.validate(data) is data


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"chunks": "not-a-list"},
        {"chunks": [{"text": "too few"}] * 3},
        {"chunks": [{"text": ""}] * 8},
        {"chunks": ["text"] * 8},
        {"chunks": [{"text": "word " * 80}] * 8},
    ],
)
def test_validate_rejects_bad_scripts(bad):
    script_gen = importlib.import_module("script_gen")
    with pytest.raises(ValueError):
        script_gen.validate(bad)


def test_call_gemini_retries_server_error_and_succeeds(monkeypatch):
    script_gen = importlib.import_module("script_gen")
    monkeypatch.setattr(script_gen.time, "sleep", lambda _s: None)
    monkeypatch.setenv("GEMINI_MODEL", "")

    calls = [
        genai_errors.ServerError(503, {"error": {"message": "overloaded"}}, None),
        SimpleNamespace(text='```{"chunks": []}```'),
    ]

    seen = []

    class FakeModels:
        def generate_content(self, **kwargs):
            seen.append(kwargs)
            item = calls.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    class FakeClient:
        def __init__(self, **_kwargs):
            self.models = FakeModels()

    import google.genai as genai_pkg

    monkeypatch.setattr(genai_pkg, "Client", FakeClient)
    assert script_gen.call_gemini("prompt", "key") == '{"chunks": []}'
    assert seen[-1]["config"].max_output_tokens == script_gen.MAX_OUTPUT_TOKENS


def test_call_deepseek_handles_none_and_retries_transient_errors(monkeypatch):
    script_gen = importlib.import_module("script_gen")
    monkeypatch.setattr(script_gen.time, "sleep", lambda _s: None)

    req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    empty_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None))])
    ok_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))])

    calls = [APITimeoutError(request=req), ok_resp]

    seen = []

    class FakeCompletions:
        def create(self, **kwargs):
            seen.append(kwargs)
            item = calls.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    import openai as openai_pkg

    monkeypatch.setattr(openai_pkg, "OpenAI", FakeOpenAI)
    assert script_gen.call_deepseek("prompt", "key") == '{"ok": true}'
    assert seen[-1]["max_tokens"] == script_gen.MAX_OUTPUT_TOKENS

    # None content should not crash strip_fences and should raise RuntimeError after retries
    calls[:] = [empty_resp, empty_resp]
    with pytest.raises(RuntimeError, match="empty response"):
        script_gen.call_deepseek("prompt", "key")

    # 5xx APIStatusError is retried; 402 raises credit RuntimeError immediately
    resp_502 = httpx.Response(502, request=req)
    calls[:] = [APIStatusError("bad gateway", response=resp_502, body=None), ok_resp]
    assert script_gen.call_deepseek("prompt", "key") == '{"ok": true}'

    resp_402 = httpx.Response(402, request=req)
    calls[:] = [APIStatusError("no credit", response=resp_402, body=None)]
    with pytest.raises(RuntimeError, match="402 Insufficient Balance"):
        script_gen.call_deepseek("prompt", "key")

    calls[:] = [APIConnectionError(request=req), ok_resp]
    assert script_gen.call_deepseek("prompt", "key") == '{"ok": true}'


def test_estimate_boundaries():
    voice_gen = importlib.import_module("voice_gen")
    assert voice_gen.estimate_boundaries("   ", 5.0) == []
    bounds = voice_gen.estimate_boundaries("hi world", 3.0)
    assert [b["text"] for b in bounds] == ["hi", "world"]
    assert bounds[0]["offset_s"] == pytest.approx(0.0)
    assert bounds[1]["offset_s"] == pytest.approx(bounds[0]["duration_s"])
    assert sum(b["duration_s"] for b in bounds) == pytest.approx(3.0)


def test_ass_timestamp():
    assemble = importlib.import_module("assemble")
    assert assemble.ass_timestamp(0) == "0:00:00.00"
    assert assemble.ass_timestamp(3661.5) == "1:01:01.50"


def test_ass_escape_strips_markup():
    assemble = importlib.import_module("assemble")
    assert assemble.ass_escape("a{b}" + chr(92) + "c\nd") == "abc d"


def test_background_groups_and_rotated_list(tmp_path, monkeypatch):
    assemble = importlib.import_module("assemble")
    for name in ("part_02.mp4", "part_00.mp4", "part_01.mp4", "partty_00.mp4", "1.mp4"):
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(assemble, "BACKGROUND_DIR", str(tmp_path))

    groups = assemble.background_groups()
    assert [pathlib.Path(p).name for p in groups["part"]] == ["part_00.mp4", "part_01.mp4", "part_02.mp4"]
    assert [pathlib.Path(p).name for p in groups["partty"]] == ["partty_00.mp4"]
    assert [pathlib.Path(p).name for p in groups["1"]] == ["1.mp4"]

    playlist = groups["part"]
    durations = {playlist[0]: 10.0, playlist[1]: 12.0, playlist[2]: 8.0}
    list_file = tmp_path / "bg.txt"
    _, rem = assemble.rotated_list(playlist, durations, 15.0, str(list_file))
    assert rem == pytest.approx(5.0)
    lines = list_file.read_text(encoding="utf-8").splitlines()
    assert lines[0].endswith("part_01.mp4'")
    assert lines[1].endswith("part_02.mp4'")
    assert lines[2].endswith("part_00.mp4'")


def test_plan_videos_packs_without_splitting(monkeypatch):
    assemble = importlib.import_module("assemble")
    monkeypatch.setattr(assemble, "MAX_VIDEO_SECONDS", 10.0)
    assert assemble.plan_videos([4.0, 5.0, 3.0, 8.0, 2.0]) == [[0, 1], [2], [3, 4]]


def test_build_ass_writes_karaoke_dialogue(tmp_path):
    assemble = importlib.import_module("assemble")
    out = tmp_path / "sub.ass"
    boundaries = [
        {"text": "Hello", "offset_s": 0.0, "duration_s": 0.4},
        {"text": "world!", "offset_s": 0.5, "duration_s": 0.5},
    ]
    assemble.build_ass(boundaries, str(out), offset=0.25)
    content = out.read_text(encoding="utf-8")
    assert "Dialogue: 0,0:00:00.25,0:00:01.25,Default,,0,0,0,," in content
    assert r"{\k40}Hello{\k10} {\k50}world!" in content


def test_caption_style_presets_and_minimal_ass_header(tmp_path, monkeypatch):
    assemble = importlib.import_module("assemble")
    bold_header = assemble.get_ass_header("bold")
    assert "DejaVu Sans,78," in bold_header
    assert ",320,1" in bold_header

    monkeypatch.setenv("CAPTION_STYLE", "minimal")
    out = tmp_path / "minimal.ass"
    assemble.build_ass([{"text": "Hi", "offset_s": 0.0, "duration_s": 0.3}], str(out))
    content = out.read_text(encoding="utf-8")
    assert "DejaVu Sans,52," in content
    assert ",160,1" in content

    with pytest.raises(ValueError, match="Unknown CAPTION_STYLE"):
        assemble.get_ass_header("neon")


def test_ffmpeg_filter_escape():
    assemble = importlib.import_module("assemble")
    escaped = assemble.ffmpeg_filter_escape(r"C:\tmp\a'b[1],c;d.ass")
    assert escaped == r"C\:/tmp/a\'b\[1\]\,c\;d.ass"
    assert json.dumps({"ok": True})  # sanity keep json imported cleanly


def test_assemble_workers_and_preset_config(monkeypatch):
    assemble = importlib.import_module("assemble")
    monkeypatch.delenv("ASSEMBLE_WORKERS", raising=False)
    monkeypatch.delenv("FFMPEG_PRESET", raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 8)
    reloaded = importlib.reload(assemble)
    assert reloaded.ASSEMBLE_WORKERS == 4
    assert reloaded.FFMPEG_PRESET == "veryfast"

    monkeypatch.setenv("ASSEMBLE_WORKERS", "2")
    monkeypatch.setenv("FFMPEG_PRESET", "ultrafast")
    reloaded = importlib.reload(assemble)
    assert reloaded.ASSEMBLE_WORKERS == 2
    assert reloaded.FFMPEG_PRESET == "ultrafast"

    # Restore default module state for subsequent tests
    monkeypatch.delenv("ASSEMBLE_WORKERS", raising=False)
    monkeypatch.delenv("FFMPEG_PRESET", raising=False)
    importlib.reload(assemble)


def test_render_segments_parallel_and_preset_arg(tmp_path, monkeypatch):
    assemble = importlib.import_module("assemble")
    monkeypatch.setattr(assemble, "SEGMENTS_DIR", str(tmp_path / "segments"))
    (tmp_path / "segments").mkdir()
    monkeypatch.setattr(assemble, "FFMPEG_PRESET", "superfast")

    recorded_cmds = []

    def fake_run(cmd, timeout=None):
        recorded_cmds.append(cmd)
        return ""

    monkeypatch.setattr(assemble, "run", fake_run)

    jobs = []
    for idx in range(3):
        b_path = tmp_path / f"chunk_{idx:02d}.json"
        b_path.write_text(
            json.dumps([{"text": f"word{idx}", "offset_s": 0.0, "duration_s": 0.4}]),
            encoding="utf-8",
        )
        jobs.append({
            "index": idx,
            "audio_path": str(tmp_path / f"chunk_{idx:02d}.mp3"),
            "boundaries_path": str(b_path),
            "bg_list": str(tmp_path / f"bg_{idx:02d}.txt"),
            "out_path": str(tmp_path / "segments" / f"chunk_{idx:02d}.mp4"),
            "trim": float(idx),
            "duration": 1.0 + idx * 0.5,
        })

    assert assemble.render_segments_parallel([]) == []
    durations = assemble.render_segments_parallel(jobs, max_workers=2)
    assert durations == [1.0, 1.5, 2.0]
    assert len(recorded_cmds) == 3
    for cmd in recorded_cmds:
        preset_idx = cmd.index("-preset")
        assert cmd[preset_idx + 1] == "superfast"


def test_ass_timestamp_clamps_negative_seconds():
    import assemble

    assert assemble.ass_timestamp(-1.5) == "0:00:00.00"
    assert assemble.ass_timestamp(0.0) == "0:00:00.00"


def test_assemble_worker_error_raises_runtime_error_and_safe_env(tmp_path, monkeypatch):
    assemble = importlib.import_module("assemble")
    monkeypatch.setenv("ASSEMBLE_WORKERS", "not-a-number")
    monkeypatch.setenv("MAX_VIDEO_SECONDS", "bad-float")
    reloaded = importlib.reload(assemble)
    assert reloaded.ASSEMBLE_WORKERS >= 1
    assert reloaded.MAX_VIDEO_SECONDS == pytest.approx(55.0)
    monkeypatch.delenv("ASSEMBLE_WORKERS", raising=False)
    monkeypatch.delenv("MAX_VIDEO_SECONDS", raising=False)
    importlib.reload(assemble)

    empty_bounds = tmp_path / "empty.json"
    empty_bounds.write_text("[]", encoding="utf-8")
    with pytest.raises(RuntimeError, match="no word timings"):
        assemble.make_segment(
            0,
            str(tmp_path / "a.mp3"),
            str(empty_bounds),
            str(tmp_path / "bg.txt"),
            str(tmp_path / "out.mp4"),
            duration=1.0,
        )


def test_voice_gen_bounded_concurrency_preserves_order(tmp_path, monkeypatch, capsys):
    import asyncio
    import re

    voice_gen = importlib.import_module("voice_gen")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "script.json").write_text(
        json.dumps({"chunks": [{"text": f"chunk {i}"} for i in range(5)]}),
        encoding="utf-8",
    )

    in_flight = 0
    max_seen = 0
    seen_order = []

    async def fake_synth_with_retry(i, _text, _audio_path, _bounds_path):
        nonlocal in_flight, max_seen
        in_flight += 1
        max_seen = max(max_seen, in_flight)
        await asyncio.sleep(0.01 * (5 - i))
        in_flight -= 1
        seen_order.append(i)
        return (2, 100 + i, False)

    monkeypatch.setattr(voice_gen, "synth_with_retry", fake_synth_with_retry)
    asyncio.run(voice_gen.main_async())

    # Tasks really overlapped (a sequential loop would give 1), but never past the cap.
    assert 1 < max_seen <= voice_gen.MAX_CONCURRENCY
    # Later chunks sleep less, so completion order differs from input order...
    assert seen_order != [0, 1, 2, 3, 4]
    # ...yet results are reported in input order.
    reported = [int(n) for n in re.findall(r"chunk \d+ ok: (\d+) bytes", capsys.readouterr().out)]
    assert reported == [100, 101, 102, 103, 104]


@pytest.mark.parametrize("raw", ["inf", "-inf", "nan", "Infinity"])
def test_assemble_env_float_rejects_non_finite(monkeypatch, raw):
    assemble = importlib.import_module("assemble")
    monkeypatch.setenv("MAX_VIDEO_SECONDS", raw)
    assert assemble._env_float("MAX_VIDEO_SECONDS", 55.0) == 55.0


def test_requirements_lock_satisfies_requirements_txt():
    """Dependabot bumps requirements.txt only; fail CI until requirements.lock is regenerated."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    root = pathlib.Path(__file__).resolve().parent.parent
    locked = {}
    for line in (root / "requirements.lock").read_text(encoding="utf-8").splitlines():
        if "==" in line and not line.lstrip().startswith("#"):
            name, version = line.split("==", 1)
            locked[canonicalize_name(name.strip())] = version.split()[0].rstrip("\\").strip()
    for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        req = Requirement(line)
        name = canonicalize_name(req.name)
        assert name in locked, f"{req.name} missing from requirements.lock; regenerate it"
        assert req.specifier.contains(locked[name], prereleases=True), (
            f"requirements.lock pins {req.name}=={locked[name]}, outside {req.specifier}; regenerate it"
        )
