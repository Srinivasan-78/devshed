"""PyMuPDF work for main.py, run in a child process by run_pdf_job.

Kept in its own uniquely named module: the child process imports the target functions by
module name, and a module called "main" can resolve to a different main.py.
"""

import os
import re
import zlib

import pymupdf
from fastapi import HTTPException

SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
MAX_PAGES = int(os.getenv("MAX_PAGES", "2000"))
MAX_PAGE_CONTENT_BYTES = int(os.getenv("MAX_PAGE_CONTENT_BYTES", str(8 * 1024 * 1024)))
MAX_SPANS = int(os.getenv("MAX_SPANS", "20000"))
# Backstop for bombs the content check can't size cheaply (other filters, form XObjects).
MAX_CHILD_MEMORY_MB = int(os.getenv("MAX_CHILD_MEMORY_MB", "2048"))


FALLBACK_FONTS = {
    # (bold, italic, serif, mono)
    (False, False, False, False): "Helvetica",
    (True, False, False, False): "Helvetica-Bold",
    (False, True, False, False): "Helvetica-Oblique",
    (True, True, False, False): "Helvetica-BoldOblique",
    (False, False, True, False): "Times-Roman",
    (True, False, True, False): "Times-Bold",
    (False, True, True, False): "Times-Italic",
    (True, True, True, False): "Times-BoldItalic",
    (False, False, False, True): "Courier",
    (True, False, False, True): "Courier-Bold",
    (False, True, False, True): "Courier-Oblique",
    (True, True, False, True): "Courier-BoldOblique",
    (False, False, True, True): "Courier",
    (True, False, True, True): "Courier-Bold",
    (False, True, True, True): "Courier-Oblique",
    (True, True, True, True): "Courier-BoldOblique",
}


def pick_fallback_font(flags: int) -> str:
    """Metric-matched PDF standard font, used only when the original font
    can't be extracted/embedded. Bits per PyMuPDF span['flags']:
    0 superscript, 1 italic, 2 serifed, 3 monospaced, 4 bold."""
    bold = bool(flags & (1 << 4))
    italic = bool(flags & (1 << 1))
    serif = bool(flags & (1 << 2))
    mono = bool(flags & (1 << 3))
    return FALLBACK_FONTS.get((bold, italic, serif, mono), "Helvetica")


def open_pdf(data: bytes):
    """Open an upload, or answer 400 saying why."""
    if not data:
        raise HTTPException(status_code=400, detail="no file content received")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="could not open this file as a PDF") from exc
    if doc.page_count > MAX_PAGES:
        count = doc.page_count
        doc.close()
        raise HTTPException(status_code=413, detail=f"PDF has {count} pages; this server accepts at most {MAX_PAGES}")
    return doc


def _content_size(doc, xref: int, cap: int) -> int:
    """Decoded size of one content stream, inflating at most cap+1 bytes of plain Flate."""
    kind, value = doc.xref_get_key(xref, "Filter")
    if kind == "xref":  # indirect /Filter: read the object it points to
        try:
            value = doc.xref_object(int(value.split()[0]), compressed=True)
        except (RuntimeError, ValueError):
            value = ""  # dangling ref: let MuPDF decide, under the child's memory limit
        kind = "null" if value == "null" else kind
    if kind == "null":
        return len(doc.xref_stream_raw(xref))
    if value.replace(" ", "") in ("/FlateDecode", "[/FlateDecode]", "/Fl", "[/Fl]"):
        try:
            return len(zlib.decompressobj().decompress(doc.xref_stream_raw(xref), cap + 1))
        except zlib.error:
            pass  # damaged: let MuPDF decode it, under the child's memory limit
    return len(doc.xref_stream(xref) or b"")


def check_page_content(pg, page_num: int):
    """Reject a page whose decompressed content stream is past the cap, before parsing it."""
    size = 0
    for xref in pg.get_contents():
        size += _content_size(pg.parent, xref, MAX_PAGE_CONTENT_BYTES - size)
        if size > MAX_PAGE_CONTENT_BYTES:
            break
    if size > MAX_PAGE_CONTENT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"page {page_num} has {size} bytes of drawing instructions; the limit is {MAX_PAGE_CONTENT_BYTES}",
        )


def _pdf_child(conn, fn, args):
    try:
        try:
            import resource  # Linux/macOS only; the container runs Linux

            limit = MAX_CHILD_MEMORY_MB * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ImportError, ValueError, OSError):
            pass
        conn.send(("ok", fn(*args)))
    except HTTPException as exc:
        conn.send(("error", exc.status_code, exc.detail))
    except Exception:  # noqa: BLE001
        conn.send(("error", 500, "PDF processing failed"))
    finally:
        conn.close()


def inspect_pdf(data: bytes, page: int):
    doc = open_pdf(data)
    try:
        if not 0 <= page < doc.page_count:
            raise HTTPException(
                status_code=400,
                detail=f"page {page} out of range: this document has {doc.page_count} pages",
            )
        pg = doc[page]
        if pg.rotation:
            # Span bboxes are in unrotated coordinates; the browser overlay assumes they are not.
            raise HTTPException(status_code=400, detail="Edit Text does not support rotated pages yet")
        check_page_content(pg, page)
        rect = pg.rect
        raw = pg.get_text("dict")

        spans = []
        sid = 0
        for block in raw.get("blocks", []):
            if block.get("type") != 0:  # 0 = text block
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "")
                    if not text.strip():
                        continue
                    if len(spans) >= MAX_SPANS:
                        raise HTTPException(
                            status_code=422,
                            detail=f"page {page} has more than {MAX_SPANS} text runs; too many to edit here",
                        )
                    color_int = span.get("color", 0)
                    r = (color_int >> 16) & 255
                    g = (color_int >> 8) & 255
                    b = color_int & 255
                    spans.append({
                        "id": sid,
                        "bbox": list(span["bbox"]),
                        "text": text,
                        "font": span.get("font", ""),
                        "size": span.get("size", 12),
                        "flags": span.get("flags", 0),
                        "color": [r, g, b],
                    })
                    sid += 1

        return {"width": rect.width, "height": rect.height, "spans": spans}
    finally:
        doc.close()


def apply_edits_pdf(data: bytes, edit_list: list) -> bytes:
    doc = open_pdf(data)
    try:
        by_page = {}
        for e in edit_list:
            page_num = e["page"]
            if not 0 <= page_num < doc.page_count:
                raise HTTPException(
                    status_code=400,
                    detail=f"edit targets page {page_num}, but this document has {doc.page_count} pages",
                )
            by_page.setdefault(page_num, []).append(e)

        for page_num, page_edits in by_page.items():
            pg = doc[page_num]
            if pg.rotation:
                raise HTTPException(status_code=400, detail="Edit Text does not support rotated pages yet")
            check_page_content(pg, page_num)

            font_cache = {}
            # basefont -> [xref, ...]; span["font"] omits the "ABCDEF+" subset tag that basefont carries
            page_fonts: dict[str, list[int]] = {}
            for f in pg.get_fonts(full=False):
                page_fonts.setdefault(SUBSET_PREFIX.sub("", f[3]), []).append(f[0])

            for e in page_edits:
                rect = pymupdf.Rect(e["bbox"])
                rect.x0 -= 1
                rect.x1 += 1
                rect.y0 -= 1
                rect.y1 += 2
                pg.add_redact_annot(rect, fill=(1, 1, 1))
            pg.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)

            for e in page_edits:
                basefont = e.get("font", "")
                cached = font_cache.get(basefont)

                if not cached and basefont in page_fonts:
                    for xref in page_fonts[basefont]:
                        try:
                            extracted = doc.extract_font(xref)
                            fontbuffer = extracted[3]
                            if fontbuffer:
                                font_obj = pymupdf.Font(fontbuffer=fontbuffer)
                                entry = [f"F_{xref}", font_obj, fontbuffer]
                                cached = entry
                                if all(font_obj.has_glyph(ord(c)) for c in e["newText"]):
                                    font_cache[basefont] = entry
                                    break
                        except Exception:  # noqa: BLE001
                            continue

                # A subset font may lack glyphs for the new text; reuse it only if it has them all.
                fontname = None
                if cached and all(cached[1].has_glyph(ord(c)) for c in e["newText"]):
                    try:
                        if cached[2] is not None:
                            pg.insert_font(fontname=cached[0], fontbuffer=cached[2])
                            cached[2] = None  # inserted once per page
                        fontname = cached[0]
                    except Exception:  # noqa: BLE001
                        fontname = None

                if not fontname:
                    fontname = pick_fallback_font(e.get("flags", 0))

                color = tuple(c / 255 for c in e.get("color", [0, 0, 0]))
                x0, _y0, _x1, y1 = e["bbox"]
                size = e.get("size", 12)
                baseline_y = y1 - size * 0.2

                try:
                    pg.insert_text((x0, baseline_y), e["newText"], fontsize=size, fontname=fontname, color=color)
                except Exception:  # noqa: BLE001
                    fallback = pick_fallback_font(e.get("flags", 0))
                    try:
                        pg.insert_text((x0, baseline_y), e["newText"], fontsize=size, fontname=fallback, color=color)
                    except Exception as exc:
                        raise HTTPException(
                            status_code=400,
                            detail=f"could not render replacement text on page {page_num}",
                        ) from exc

        return doc.tobytes()
    finally:
        doc.close()
