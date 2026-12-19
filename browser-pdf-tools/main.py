"""
PDF Tools backend — real text editing via PyMuPDF (MuPDF core).

Endpoints:
  GET  /health            -> liveness check
  POST /api/inspect       -> extract real text spans (position, font, size, color) for a page
  POST /api/apply-edits   -> redact original spans and redraw replacements, reusing the
                              PDF's actual embedded font where possible; falls back to a
                              metric-matched standard font (bold/italic/serif/mono detected
                              from the span's font flags) only when the original font can't
                              be extracted (e.g. a non-embedded base font).

Run:
    pip install -r requirements.txt
    uvicorn main:app --host 0.0.0.0 --port 8000
"""

import json
import math
import multiprocessing
import os
import threading
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from pdf_work import (  # noqa: F401 - re-exported for callers and tests
    FALLBACK_FONTS,
    MAX_PAGE_CONTENT_BYTES,
    MAX_PAGES,
    MAX_SPANS,
    _pdf_child,
    apply_edits_pdf,
    check_page_content,
    inspect_pdf,
    open_pdf,
    pick_fallback_font,
)

app = FastAPI(title="PDF Tools backend")

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))
# Whole request = the PDF plus the multipart framing and the edits field.
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 2 * 1024 * 1024
MAX_EDITS = 500
MAX_NEW_TEXT_CHARS = 1000
_env_origins = os.getenv("ALLOWED_ORIGINS")
_raw_origins = _env_origins if _env_origins is not None else "http://localhost:8000,http://127.0.0.1:8000"
ALLOWED_ORIGINS = [o.strip() for o in _raw_origins.split(",") if o.strip()]
# A small PDF can hold millions of content operators, so PyMuPDF work runs in a child
# process that is killed at the deadline (a thread cannot be stopped), behind caps that
# reject the obvious bombs before any parsing.
PDF_WORK_TIMEOUT_S = float(os.getenv("PDF_WORK_TIMEOUT_S", "20"))
MAX_CONCURRENT_PDF_JOBS = int(os.getenv("MAX_CONCURRENT_PDF_JOBS", "2"))
_pdf_jobs = threading.BoundedSemaphore(MAX_CONCURRENT_PDF_JOBS)
# forkserver (Linux) is cheap and fork-safe under uvicorn's threads; spawn elsewhere.
_mp = multiprocessing.get_context("forkserver" if "forkserver" in multiprocessing.get_all_start_methods() else "spawn")
# Browsers cannot send a custom header cross-origin without a CORS preflight, so requiring
# one stops other sites from firing "simple" form POSTs at a local backend.
CLIENT_HEADER_VALUE = "devshed-pdf"


# Registered before CORS so CORS wraps it and the browser can read the 413.
class RejectOversizedRequestsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        raw_len = headers.get(b"content-length", b"").decode("latin1")
        if raw_len.isdigit() and int(raw_len) > MAX_REQUEST_BYTES:
            resp = JSONResponse(
                status_code=413,
                content={"detail": f"upload exceeds {MAX_UPLOAD_BYTES} byte limit"},
            )
            await resp(scope, receive, send)
            return

        total = 0

        async def bounded_receive():
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > MAX_REQUEST_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"upload exceeds {MAX_UPLOAD_BYTES} byte limit",
                    )
            return message

        try:
            await self.app(scope, bounded_receive, send)
        except HTTPException as exc:
            if exc.status_code == 413:
                resp = JSONResponse(status_code=413, content={"detail": exc.detail})
                await resp(scope, receive, send)
                return
            raise


app.add_middleware(RejectOversizedRequestsMiddleware)


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    # Local development pages (any port) work without explicit ALLOWED_ORIGINS configuration.
    allow_origin_regex=None if _env_origins is not None else r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Requested-With"],
)


def require_client_header(x_requested_with: Annotated[str | None, Header()] = None):
    if x_requested_with != CLIENT_HEADER_VALUE:
        raise HTTPException(status_code=403, detail=f"missing X-Requested-With: {CLIENT_HEADER_VALUE} header")


def read_upload_bounded(file: UploadFile) -> bytes:
    """Read an uploaded file in chunks while enforcing MAX_UPLOAD_BYTES."""
    chunks = []
    total = 0
    chunk_size = 64 * 1024
    while True:
        chunk = file.file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"uploaded file exceeds {MAX_UPLOAD_BYTES} byte limit",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def run_pdf_job(fn, *args):
    """Run fn(*args) in a child process, killed after PDF_WORK_TIMEOUT_S."""
    if not _pdf_jobs.acquire(timeout=PDF_WORK_TIMEOUT_S):
        raise HTTPException(status_code=503, detail="server is busy with other PDFs; try again shortly")
    try:
        parent, child = _mp.Pipe(duplex=False)
        proc = _mp.Process(target=_pdf_child, args=(child, fn, args), daemon=True)
        proc.start()
        child.close()
        try:
            if not parent.poll(PDF_WORK_TIMEOUT_S):
                raise HTTPException(
                    status_code=422,
                    detail=f"PDF is too complex: processing exceeded {PDF_WORK_TIMEOUT_S:g} s",
                )
            msg = parent.recv()
        except EOFError as exc:
            raise HTTPException(status_code=500, detail="PDF processing crashed") from exc
        finally:
            parent.close()
            if proc.is_alive():
                proc.kill()
            proc.join()
    finally:
        _pdf_jobs.release()
    if msg[0] == "error":
        raise HTTPException(status_code=msg[1], detail=msg[2])
    return msg[1]


def parse_edits(edits: str):
    """Validate the edits form field before any of it is trusted."""
    try:
        edit_list = json.loads(edits)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="edits is not valid JSON") from exc

    if not isinstance(edit_list, list):
        raise HTTPException(status_code=400, detail="edits must be a JSON array")
    if len(edit_list) > MAX_EDITS:
        raise HTTPException(status_code=400, detail=f"too many edits (max {MAX_EDITS})")

    for i, e in enumerate(edit_list):
        if not isinstance(e, dict):
            raise HTTPException(status_code=400, detail=f"edits[{i}] is not an object")
        if not isinstance(e.get("page"), int) or isinstance(e.get("page"), bool):
            raise HTTPException(status_code=400, detail=f"edits[{i}].page must be an integer")
        bbox = e.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise HTTPException(status_code=400, detail=f"edits[{i}].bbox must be four numbers")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise HTTPException(status_code=400, detail=f"edits[{i}].bbox must be four finite numbers")
        x0, y0, x1, y1 = bbox
        if not (x0 < x1 and y0 < y1):
            raise HTTPException(status_code=400, detail=f"edits[{i}].bbox must have x0 < x1 and y0 < y1")
        if not isinstance(e.get("newText"), str):
            raise HTTPException(status_code=400, detail=f"edits[{i}].newText must be a string")
        if len(e["newText"]) > MAX_NEW_TEXT_CHARS:
            raise HTTPException(status_code=400, detail=f"edits[{i}].newText exceeds {MAX_NEW_TEXT_CHARS} characters")
        if "size" in e:
            size = e["size"]
            if not isinstance(size, (int, float)) or isinstance(size, bool) or not (0 < size <= 1000):
                raise HTTPException(status_code=400, detail=f"edits[{i}].size must be a number in (0, 1000]")
        if "flags" in e:
            flags = e["flags"]
            if not isinstance(flags, int) or isinstance(flags, bool):
                raise HTTPException(status_code=400, detail=f"edits[{i}].flags must be an integer")
        if "font" in e and not isinstance(e["font"], str):
            raise HTTPException(status_code=400, detail=f"edits[{i}].font must be a string")
        if "color" in e:
            color = e["color"]
            if (
                not isinstance(color, (list, tuple))
                or len(color) != 3
                or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and 0 <= c <= 255 for c in color)
            ):
                raise HTTPException(status_code=400, detail=f"edits[{i}].color must be three numbers in [0, 255]")

    return edit_list


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/inspect", dependencies=[Depends(require_client_header)])
def inspect(file: Annotated[UploadFile, File()], page: Annotated[int, Form()]):
    return run_pdf_job(inspect_pdf, read_upload_bounded(file), page)


@app.post("/api/apply-edits", dependencies=[Depends(require_client_header)])
def apply_edits(file: Annotated[UploadFile, File()], edits: Annotated[str, Form()]):
    data = read_upload_bounded(file)
    edit_list = parse_edits(edits)
    # Plain Response: StreamingResponse over BytesIO iterates line by line (20 MB took ~27 s).
    return Response(
        content=run_pdf_job(apply_edits_pdf, data, edit_list),
        media_type="application/pdf",
        headers={"Content-Disposition": "attachment; filename=edited.pdf"},
    )
