import io
import re
from typing import List, Optional, Tuple
import fitz
import pdfplumber

from backend.app.services.menu_import.models import TableRegion, TextLine

_BOLD_FONT_RE = re.compile(r"(bold|black|heavy|semibold|demi|medi)", re.IGNORECASE)
_ITALIC_FONT_RE = re.compile(r"(italic|oblique|slant)", re.IGNORECASE)


def extract_digital_page(
    fitz_page: fitz.Page,
    plumber_page: Optional[object],
    page_number: int,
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
            pieces: List[str] = []
            max_chars = 0
            dominant_size = 11.0
            dominant_font = ""
            bold_chars = 0
            italic_chars = 0
            total_chars = 0

            for span in spans:
                txt = span.get("text", "")
                if not txt:
                    continue
                pieces.append(txt)
                stripped_len = len(txt.strip())
                if stripped_len == 0:
                    continue
                total_chars += stripped_len
                size = float(span.get("size", 11.0))
                font = str(span.get("font", ""))
                flags = int(span.get("flags", 0))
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

            joined = re.sub(r"\s+", " ", "".join(pieces)).strip()
            if not joined:
                continue
            bbox = raw_line.get("bbox", (0.0, 0.0, 0.0, 0.0))
            lines.append(
                TextLine(
                    text=joined,
                    page_number=page_number,
                    x0=float(bbox[0]),
                    y0=float(bbox[1]),
                    x1=float(bbox[2]),
                    y1=float(bbox[3]),
                    font_size=round(dominant_size, 2),
                    is_bold=(bold_chars >= max(1, total_chars * 0.5)),
                    is_italic=(italic_chars >= max(1, total_chars * 0.5)),
                    font_name=dominant_font,
                    source="digital",
                    ocr_confidence=None,
                )
            )

    # Extract structured tables via pdfplumber if present
    if plumber_page is not None:
        try:
            found_tables = plumber_page.find_tables() or []
            for tbl in found_tables:
                raw_rows = tbl.extract() or []
                cleaned_rows: List[List[str]] = []
                for row in raw_rows:
                    cleaned = [
                        re.sub(r"\s+", " ", (cell or "")).strip()
                        for cell in row
                    ]
                    if any(cleaned):
                        cleaned_rows.append(cleaned)
                if len(cleaned_rows) >= 2 and any(len(r) >= 2 for r in cleaned_rows):
                    bx0, by0, bx1, by1 = tbl.bbox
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

    digital_char_count = sum(len(l.text.replace(" ", "")) for l in lines)
    page_area = max(1.0, float(fitz_page.rect.width * fitz_page.rect.height))
    image_area = 0.0
    try:
        for img_info in fitz_page.get_image_info(xrefs=False):
            ib = img_info.get("bbox")
            if ib:
                image_area += max(0.0, (ib[2] - ib[0]) * (ib[3] - ib[1]))
    except Exception:
        pass

    has_large_image = (image_area / page_area) > 0.25
    needs_ocr = digital_char_count < 20 or (has_large_image and digital_char_count < 80)

    return lines, tables, needs_ocr


def open_pdfplumber_doc(raw_bytes: bytes):
    try:
        return pdfplumber.open(io.BytesIO(raw_bytes))
    except Exception:
        return None
