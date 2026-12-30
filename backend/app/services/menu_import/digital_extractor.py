import io
import re
from typing import Callable, List, Optional, Tuple
import fitz
import pdfplumber

from backend.app.services.menu_import.models import TableRegion, TextLine

_BOLD_FONT_RE = re.compile(r"(bold|black|heavy|semibold|demi|medi)", re.IGNORECASE)
_ITALIC_FONT_RE = re.compile(r"(italic|oblique|slant)", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_DIGIT_RE = re.compile(r"\d")
_TRAILING_DIGIT_RE = re.compile(r"\d+\s*$")


def extract_digital_page(
    fitz_page: fitz.Page,
    plumber_page: Optional[object] = None,
    page_number: int = 1,
    plumber_page_provider: Optional[Callable[[], Optional[object]]] = None,
) -> Tuple[List[TextLine], List[TableRegion], bool]:
    """
    Extract digital text lines with coordinates/font metadata and tables.
    Returns (lines, tables, needs_ocr_supplement).
    """
    lines: List[TextLine] = []
    tables: List[TableRegion] = []

    text_dict = fitz_page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
    for block in text_dict.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for raw_line in block.get("lines", []):
            spans = raw_line.get("spans", [])
            if not spans:
                continue

            # Split spans within a PyMuPDF line into separate segments when separated
            # by large horizontal gaps (e.g. multi-column lines or right-aligned prices),
            # while inserting spaces across small gaps so words never glue together.
            segments: List[List[dict]] = []
            current_seg: List[dict] = []
            prev_span_x1: Optional[float] = None

            for span in spans:
                txt = span.get("text", "")
                if not txt:
                    continue
                sbbox = span.get("bbox")
                if txt.strip():
                    sx0 = float(sbbox[0]) if sbbox else 0.0
                    sx1 = float(sbbox[2]) if sbbox else sx0
                    ssize = float(span.get("size", 11.0))
                    gap = (sx0 - prev_span_x1) if (prev_span_x1 is not None and sbbox) else 0.0
                    if current_seg and gap >= max(18.0, ssize * 1.8):
                        segments.append(current_seg)
                        current_seg = [span]
                    else:
                        if (
                            current_seg
                            and gap >= max(1.5, ssize * 0.16)
                            and not current_seg[-1].get("text", "").endswith((" ", "\t"))
                            and not txt.startswith((" ", "\t"))
                        ):
                            current_seg.append({"text": " ", "size": ssize, "font": "", "flags": 0})
                        current_seg.append(span)
                    if sbbox:
                        prev_span_x1 = sx1
                else:
                    if current_seg:
                        current_seg.append(span)

            if current_seg:
                segments.append(current_seg)

            line_bbox = raw_line.get("bbox", (0.0, 0.0, 0.0, 0.0))
            for seg_spans in segments:
                pieces: List[str] = []
                max_chars = 0
                dominant_size = 11.0
                dominant_font = ""
                dominant_color = 0
                bold_chars = 0
                italic_chars = 0
                total_chars = 0
                seg_x0 = float(line_bbox[2])
                seg_y0 = float(line_bbox[3])
                seg_x1 = float(line_bbox[0])
                seg_y1 = float(line_bbox[1])
                has_span_bbox = False

                for span in seg_spans:
                    txt = span.get("text", "")
                    if not txt:
                        continue
                    pieces.append(txt)
                    stripped_len = len(txt.strip())
                    if stripped_len == 0:
                        continue
                    sbbox = span.get("bbox")
                    if sbbox:
                        has_span_bbox = True
                        seg_x0 = min(seg_x0, float(sbbox[0]))
                        seg_y0 = min(seg_y0, float(sbbox[1]))
                        seg_x1 = max(seg_x1, float(sbbox[2]))
                        seg_y1 = max(seg_y1, float(sbbox[3]))
                    total_chars += stripped_len
                    size = float(span.get("size", 11.0))
                    font = str(span.get("font", ""))
                    flags = int(span.get("flags", 0))
                    color = int(span.get("color", 0))
                    is_b = bool(flags & 16) or bool(_BOLD_FONT_RE.search(font))
                    is_i = bool(flags & 2) or bool(_ITALIC_FONT_RE.search(font))
                    if is_b:
                        bold_chars += stripped_len
                    if is_i:
                        italic_chars += stripped_len
                    if stripped_len >= max_chars:
                        max_chars = stripped_len
                        dominant_size = size
                        dominant_font = font
                        dominant_color = color

                joined = _WS_RE.sub(" ", "".join(pieces)).strip()
                if not joined:
                    continue
                if not has_span_bbox:
                    seg_x0, seg_y0, seg_x1, seg_y1 = (
                        float(line_bbox[0]),
                        float(line_bbox[1]),
                        float(line_bbox[2]),
                        float(line_bbox[3]),
                    )
                lines.append(
                    TextLine(
                        text=joined,
                        page_number=page_number,
                        x0=seg_x0,
                        y0=seg_y0,
                        x1=seg_x1,
                        y1=seg_y1,
                        font_size=round(dominant_size, 2),
                        is_bold=(bold_chars >= max(1, total_chars * 0.5)),
                        is_italic=(italic_chars >= max(1, total_chars * 0.5)),
                        font_name=dominant_font,
                        source="digital",
                        ocr_confidence=None,
                        text_color=dominant_color,
                    )
                )

    digital_char_count = sum(len(l.text.replace(" ", "")) for l in lines)
    h_edges = 0
    v_edges = 0
    if digital_char_count >= 10:
        # Inspect vector drawings ONCE only on digital pages (skips outlined-glyph scanned pages cleanly)
        try:
            page_w = float(fitz_page.rect.width)
            page_h = float(fitz_page.rect.height)
            underlines: List[Tuple[float, float, float]] = []
            boxes: List[Tuple[float, float, float, float]] = []
            drawings = fitz_page.get_drawings() or []
            for d in drawings:
                rect = d.get("rect")
                if rect is not None:
                    rw = float(rect.width)
                    rh = float(rect.height)
                    if rw >= 24.0:
                        if rh <= 4.0 and rw <= page_w * 0.96:
                            underlines.append((float(rect.x0), float(rect.x1), float(rect.y0)))
                        elif 6.0 <= rh <= 55.0 and rh < page_h * 0.25 and rw <= page_w * 0.96:
                            boxes.append((float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)))

                items = d.get("items") or ()
                if items:
                    for it in items:
                        kind = it[0]
                        if kind == "l" and len(it) >= 3:
                            p0, p1 = it[1], it[2]
                            dx = abs(float(p1.x) - float(p0.x))
                            dy = abs(float(p1.y) - float(p0.y))
                            if dy <= 2.5 and dx >= 18.0:
                                h_edges += 1
                            elif dx <= 2.5 and dy >= 10.0:
                                v_edges += 1
                        elif kind == "re" and len(it) >= 2:
                            rr = it[1]
                            rrw, rrh = float(rr.width), float(rr.height)
                            if rrw >= 18.0 and rrh >= 8.0:
                                h_edges += 2
                                v_edges += 2
                            elif rrh <= 3.0 and rrw >= 18.0:
                                h_edges += 1
                            elif rrw <= 3.0 and rrh >= 10.0:
                                v_edges += 1
                elif rect is not None:
                    rw, rh = float(rect.width), float(rect.height)
                    if rw >= 18.0 and rh >= 8.0:
                        h_edges += 2
                        v_edges += 2
                    elif rh <= 3.0 and rw >= 18.0:
                        h_edges += 1
                    elif rw <= 3.0 and rh >= 10.0:
                        v_edges += 1

            if underlines or boxes:
                for ln in lines:
                    for ux0, ux1, uy in underlines:
                        overlap = min(ln.x1, ux1) - max(ln.x0, ux0)
                        if overlap >= min(ln.width, ux1 - ux0) * 0.45 and ln.y0 <= uy <= ln.y1 + 8.0:
                            ln.has_decoration = True
                            break
                    if not ln.has_decoration and boxes:
                        for bx0, by0, bx1, by1 in boxes:
                            if (
                                bx0 <= ln.x0 + 4.0
                                and bx1 >= ln.x1 - 4.0
                                and by0 <= ln.y0 + 4.0
                                and by1 >= ln.y1 - 4.0
                                and (by1 - by0) <= ln.height * 2.8
                            ):
                                ln.has_decoration = True
                                break
        except Exception:
            pass

    has_table_geometry = (h_edges >= 3 and v_edges >= 2) or (h_edges >= 2 and v_edges >= 3)

    # Run expensive pdfplumber table detection ONLY on digital pages with table grid geometry
    if digital_char_count >= 10 and has_table_geometry:
        if plumber_page is None and plumber_page_provider is not None:
            plumber_page = plumber_page_provider()
        if plumber_page is not None:
            try:
                found_tables = plumber_page.find_tables() or []
                for tbl in found_tables:
                    raw_rows = tbl.extract() or []
                    # Skip decorative page/column box containers where single cells hold multiple
                    # newline-separated dishes; let PyMuPDF lines + layout analyzer handle them.
                    is_layout_box = False
                    for r in raw_rows:
                        for cell in r:
                            if cell and cell.count("\n") >= 2:
                                sub_lines = [s.strip() for s in cell.splitlines() if s.strip()]
                                priced_subs = sum(1 for s in sub_lines if _TRAILING_DIGIT_RE.search(s))
                                if priced_subs >= 2 or (len(raw_rows) <= 3 and len(sub_lines) >= 4):
                                    is_layout_box = True
                                    break
                        if is_layout_box:
                            break
                    if is_layout_box:
                        continue

                    bx0, by0, bx1, by1 = tbl.bbox
                    cleaned_rows: List[List[str]] = []
                    tbl_row_objs = getattr(tbl, "rows", None) or []
                    for r_idx, row in enumerate(raw_rows):
                        cleaned = [
                            _WS_RE.sub(" ", (cell or "")).strip()
                            for cell in row
                        ]
                        if not any(cleaned):
                            continue
                        non_empty_cells = [c for c in cleaned if c]
                        # Repair unmerged section-banner words sliced across table gridlines by pdfplumber
                        if (
                            len(non_empty_cells) >= 2
                            and not any(_DIGIT_RE.search(c) for c in non_empty_cells)
                        ):
                            compact_row = _WS_RE.sub("", "".join(non_empty_cells))
                            ry0, ry1 = float(by0) - 4.0, float(by1) + 4.0
                            if r_idx < len(tbl_row_objs) and getattr(tbl_row_objs[r_idx], "bbox", None):
                                rb = tbl_row_objs[r_idx].bbox
                                ry0, ry1 = float(rb[1]) - 4.0, float(rb[3]) + 4.0
                            intact_line = next(
                                (
                                    ln
                                    for ln in lines
                                    if ln.x0 >= float(bx0) - 8.0
                                    and ln.x1 <= float(bx1) + 8.0
                                    and ry0 <= ln.y_center <= ry1
                                    and _WS_RE.sub("", ln.text) == compact_row
                                ),
                                None,
                            )
                            if intact_line is not None:
                                cleaned = [intact_line.text.strip()] + [""] * (len(cleaned) - 1)
                        cleaned_rows.append(cleaned)
                    if len(cleaned_rows) >= 2 and any(len(r) >= 2 for r in cleaned_rows):
                        tables.append(
                            TableRegion(
                                page_number=page_number,
                                x0=float(bx0),
                                y0=float(by0),
                                x1=float(bx1),
                                y1=float(by1),
                                rows=cleaned_rows,
                            )
                        )
            except Exception:
                pass

    if digital_char_count >= 80:
        needs_ocr = False
    elif digital_char_count < 20:
        needs_ocr = True
    else:
        page_area = max(1.0, float(fitz_page.rect.width * fitz_page.rect.height))
        image_area = 0.0
        try:
            for img_info in fitz_page.get_image_info(xrefs=False):
                ib = img_info.get("bbox")
                if ib:
                    image_area += max(0.0, (ib[2] - ib[0]) * (ib[3] - ib[1]))
        except Exception:
            pass
        needs_ocr = (image_area / page_area) > 0.25

    return lines, tables, needs_ocr


def open_pdfplumber_doc(raw_bytes: bytes):
    try:
        return pdfplumber.open(io.BytesIO(raw_bytes))
    except Exception:
        return None
