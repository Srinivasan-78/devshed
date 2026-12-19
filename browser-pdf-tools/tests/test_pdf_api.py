import json
import sys
import time
from pathlib import Path

import pymupdf
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as pdf_main
import pdf_work

client = TestClient(pdf_main.app, headers={"X-Requested-With": pdf_main.CLIENT_HEADER_VALUE})


def _make_pdf(text: str = "Hello DevShed", rotation: int = 0) -> bytes:
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), text, fontsize=14)
    if rotation:
        pg.set_rotation(rotation)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def test_health_endpoint():
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_pick_fallback_font_flags():
    assert pdf_main.pick_fallback_font(0) == "Helvetica"
    assert pdf_main.pick_fallback_font(1 << 4) == "Helvetica-Bold"
    assert pdf_main.pick_fallback_font((1 << 4) | (1 << 1) | (1 << 2)) == "Times-BoldItalic"
    assert pdf_main.pick_fallback_font(1 << 3) == "Courier"


def test_parse_edits_validation():
    valid = '[{"page": 0, "bbox": [10, 20, 100, 40], "newText": "hi", "size": 12, "color": [0, 0, 0]}]'
    parsed = pdf_main.parse_edits(valid)
    assert len(parsed) == 1

    too_many = json.dumps(
        [{"page": 0, "bbox": [0, 0, 10, 10], "newText": "x"}] * (pdf_main.MAX_EDITS + 1)
    )
    too_long = json.dumps(
        [{"page": 0, "bbox": [0, 0, 10, 10], "newText": "a" * (pdf_main.MAX_NEW_TEXT_CHARS + 1)}]
    )

    for bad in [
        "not-json",
        "{}",
        '[{"page": true, "bbox": [0,0,1,1], "newText": "x"}]',
        '[{"page": 0, "bbox": [0,0,1], "newText": "x"}]',
        '[{"page": 0, "bbox": [0,0,1,1], "newText": "x", "color": [300, 0, 0]}]',
        '[{"page": 0, "bbox": [0,0,1,1], "newText": "x", "size": -5}]',
        '[{"page": 0, "bbox": [NaN, 0, 10, 10], "newText": "x"}]',
        '[{"page": 0, "bbox": [0, Infinity, 10, 10], "newText": "x"}]',
        '[{"page": 0, "bbox": [0, 0, -Infinity, 10], "newText": "x"}]',
        '[{"page": 0, "bbox": [10, 0, 10, 10], "newText": "x"}]',
        '[{"page": 0, "bbox": [0, 20, 10, 10], "newText": "x"}]',
        too_many,
        too_long,
    ]:
        with pytest.raises(HTTPException) as exc:
            pdf_main.parse_edits(bad)
        assert exc.value.status_code == 400


def test_inspect_and_apply_edits_roundtrip():
    pdf_bytes = _make_pdf("Hello DevShed")

    res = client.post(
        "/api/inspect",
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
        data={"page": "0"},
    )
    assert res.status_code == 200
    body = res.json()
    assert len(body["spans"]) >= 1
    span = body["spans"][0]

    edits = [{"page": 0, "bbox": span["bbox"], "newText": "Updated", "size": 14, "color": [0, 0, 0]}]

    res2 = client.post(
        "/api/apply-edits",
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
        data={"edits": json.dumps(edits)},
    )
    assert res2.status_code == 200
    assert res2.headers["content-type"] == "application/pdf"

    out = pymupdf.open(stream=res2.content, filetype="pdf")
    text = out[0].get_text()
    out.close()
    assert "Updated" in text
    assert "Hello" not in text


def test_inspect_error_cases():
    # Empty file
    res_empty = client.post(
        "/api/inspect",
        files={"file": ("empty.pdf", b"", "application/pdf")},
        data={"page": "0"},
    )
    assert res_empty.status_code == 400

    # Corrupt PDF
    res_corrupt = client.post(
        "/api/inspect",
        files={"file": ("corrupt.pdf", b"not a pdf", "application/pdf")},
        data={"page": "0"},
    )
    assert res_corrupt.status_code == 400

    # Out-of-range page
    pdf_bytes = _make_pdf()
    res_oor = client.post(
        "/api/inspect",
        files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
        data={"page": "5"},
    )
    assert res_oor.status_code == 400

    # Rotated page
    rotated_bytes = _make_pdf(rotation=90)
    res_rot = client.post(
        "/api/inspect",
        files={"file": ("rotated.pdf", rotated_bytes, "application/pdf")},
        data={"page": "0"},
    )
    assert res_rot.status_code == 400
    assert "rotated" in res_rot.json()["detail"].lower()


def test_apply_edits_error_cases():
    rotated_bytes = _make_pdf(rotation=90)
    edits = [{"page": 0, "bbox": [10, 10, 100, 30], "newText": "Updated"}]
    res_rot = client.post(
        "/api/apply-edits",
        files={"file": ("rotated.pdf", rotated_bytes, "application/pdf")},
        data={"edits": json.dumps(edits)},
    )
    assert res_rot.status_code == 400
    assert "rotated" in res_rot.json()["detail"].lower()

    pdf_bytes = _make_pdf()
    for bad_edits in [
        [{"page": 0, "bbox": [0, 0, 10, 10], "newText": "x"}] * (pdf_main.MAX_EDITS + 1),
        [{"page": 0, "bbox": [0, 0, 10, 10], "newText": "a" * (pdf_main.MAX_NEW_TEXT_CHARS + 1)}],
        [{"page": 0, "bbox": [float("nan"), 0, 10, 10], "newText": "x"}],
        [{"page": 0, "bbox": [0, 0, float("inf"), 10], "newText": "x"}],
    ]:
        # json.dumps with allow_nan=True emits NaN/Infinity which parse_edits must reject
        res = client.post(
            "/api/apply-edits",
            files={"file": ("sample.pdf", pdf_bytes, "application/pdf")},
            data={"edits": json.dumps(bad_edits, allow_nan=True)},
        )
        assert res.status_code == 400


def test_max_upload_bytes_413(monkeypatch):
    monkeypatch.setattr(pdf_main, "MAX_UPLOAD_BYTES", 100)
    monkeypatch.setattr(pdf_main, "MAX_REQUEST_BYTES", 200)

    # Oversized Content-Length rejected by middleware
    res_cl = client.post(
        "/api/inspect",
        files={"file": ("big.pdf", b"x" * 300, "application/pdf")},
        data={"page": "0"},
    )
    assert res_cl.status_code == 413

    # Chunked / no Content-Length upload exceeding MAX_REQUEST_BYTES rejected by middleware
    boundary = "----testboundary"
    body_bytes = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="page"\r\n\r\n0\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="big.pdf"\r\n'
        f"Content-Type: application/pdf\r\n\r\n"
    ).encode() + (b"x" * 300) + f"\r\n--{boundary}--\r\n".encode()

    def chunk_gen():
        for i in range(0, len(body_bytes), 50):
            yield body_bytes[i : i + 50]

    res_chunked = client.post(
        "/api/inspect",
        content=chunk_gen(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert res_chunked.status_code == 413

    # Within MAX_REQUEST_BYTES but exceeding MAX_UPLOAD_BYTES rejected by read_upload_bounded
    monkeypatch.setattr(pdf_main, "MAX_REQUEST_BYTES", 2048)
    res_file = client.post(
        "/api/inspect",
        files={"file": ("big.pdf", b"x" * 150, "application/pdf")},
        data={"page": "0"},
    )
    assert res_file.status_code == 413


def test_post_without_client_header_403():
    bare = TestClient(pdf_main.app)
    pdf_bytes = _make_pdf()
    res = bare.post("/api/inspect", files={"file": ("s.pdf", pdf_bytes, "application/pdf")}, data={"page": "0"})
    assert res.status_code == 403
    res = bare.post(
        "/api/apply-edits",
        headers={"X-Requested-With": "XMLHttpRequest"},
        files={"file": ("s.pdf", pdf_bytes, "application/pdf")},
        data={"edits": "[]"},
    )
    assert res.status_code == 403


def test_pdf_complexity_caps(monkeypatch):
    # Caps are checked inside the worker; call it in-process so monkeypatch applies.
    pdf_bytes = _make_pdf("one two")
    monkeypatch.setattr(pdf_work, "MAX_PAGE_CONTENT_BYTES", 10)
    with pytest.raises(HTTPException) as exc:
        pdf_main.inspect_pdf(pdf_bytes, 0)
    assert exc.value.status_code == 413

    monkeypatch.setattr(pdf_work, "MAX_PAGE_CONTENT_BYTES", 10**6)
    monkeypatch.setattr(pdf_work, "MAX_SPANS", 0)
    with pytest.raises(HTTPException) as exc:
        pdf_main.inspect_pdf(pdf_bytes, 0)
    assert exc.value.status_code == 422

    monkeypatch.setattr(pdf_work, "MAX_PAGES", 0)
    with pytest.raises(HTTPException) as exc:
        pdf_main.open_pdf(pdf_bytes)
    assert exc.value.status_code == 413


@pytest.mark.parametrize("filt", [b"/FlateDecode", b"/Fl", b"[/FlateDecode]", b"5 0 R"])
def test_content_check_inflates_flate_only_up_to_cap(monkeypatch, filt):
    """A tiny upload that inflates far past the cap is rejected without inflating it all."""
    import zlib

    monkeypatch.setattr(pdf_work, "MAX_PAGE_CONTENT_BYTES", 1000)
    inflated = []
    real = zlib.decompressobj
    monkeypatch.setattr(pdf_work.zlib, "decompressobj", lambda: _Spy(real(), inflated))
    comp = zlib.compress(b" " * 5_000_000)
    pdf = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R>>endobj\n"
        b"5 0 obj/FlateDecode endobj\n"
        b"4 0 obj<</Length " + str(len(comp)).encode() + b"/Filter " + filt + b">>stream\n" + comp
        + b"\nendstream endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    )
    with pytest.raises(HTTPException) as exc:
        pdf_main.inspect_pdf(pdf, 0)
    assert exc.value.status_code == 413
    assert inflated and max(inflated) <= 1001


class _Spy:
    def __init__(self, inner, sizes):
        self.inner, self.sizes = inner, sizes

    def decompress(self, data, max_length=0):
        out = self.inner.decompress(data, max_length)
        self.sizes.append(len(out))
        return out


def test_pdf_job_killed_at_deadline(monkeypatch):
    monkeypatch.setattr(pdf_main, "PDF_WORK_TIMEOUT_S", 0.5)
    t = time.monotonic()
    with pytest.raises(HTTPException) as exc:
        pdf_main.run_pdf_job(time.sleep, 30)
    assert exc.value.status_code == 422
    assert time.monotonic() - t < 15  # spawn start-up included; far below the 30 s sleep
