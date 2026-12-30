import re
from typing import List, Tuple

from backend.app.services.menu_import.models import TextLine

_PRICE_ONLY_RE = re.compile(
    r"^(?:[\u20b9]|Rs\.?|INR)?\s*\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?\s*(?:/-)?$",
    re.IGNORECASE,
)
_ENDS_WITH_PRICE_RE = re.compile(
    r"(?:\s|[-:\u2013\u2014.])(?:[\u20b9]|Rs\.?|INR)?\s*\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?\s*(?:/-)?$",
    re.IGNORECASE,
)


def _detect_column_gutters(lines: List[TextLine], page_width: float) -> List[float]:
    """
    Find vertical whitespace gutters splitting multi-column layouts.
    Uses non-price lines to locate true text columns so right-aligned price
    columns are never mistaken for separate dish columns.
    Returns sorted list of gutter x-midpoints.
    """
    if len(lines) < 4 or page_width <= 0:
        return []

    # Exclude wide banner lines (> 62% of page width) and price-only lines
    text_lines = [
        l for l in lines
        if l.width < page_width * 0.62 and not _PRICE_ONLY_RE.match(l.text.strip())
    ]
    if len(text_lines) < 4:
        return []

    price_lines = [l for l in lines if _PRICE_ONLY_RE.match(l.text.strip())]

    bins = 100
    bin_width = page_width / bins
    occupancy = [0] * bins

    for line in text_lines:
        start_bin = max(0, min(bins - 1, int(line.x0 / bin_width)))
        end_bin = max(0, min(bins - 1, int(line.x1 / bin_width)))
        for b in range(start_bin, end_bin + 1):
            occupancy[b] += 1

    occupied_indices = [i for i, count in enumerate(occupancy) if count > 0]
    if not occupied_indices:
        return []
    first_occ, last_occ = occupied_indices[0], occupied_indices[-1]

    gutters: List[float] = []
    min_gutter_bins = 3  # >= 3% of page width
    i = first_occ
    while i <= last_occ:
        if occupancy[i] == 0:
            j = i
            while j <= last_occ and occupancy[j] == 0:
                j += 1
            if (j - i) >= min_gutter_bins:
                gap_start = i * bin_width
                gap_end = j * bin_width
                # Place gutter after any right-aligned prices belonging to the left column
                prices_in_gap = [p for p in price_lines if p.x0 >= gap_start and p.x1 <= gap_end]
                if prices_in_gap:
                    max_px1 = max(p.x1 for p in prices_in_gap)
                    mid_x = (max_px1 + gap_end) / 2.0
                else:
                    mid_x = (gap_start + gap_end) / 2.0

                left_count = sum(1 for l in text_lines if l.x1 <= mid_x)
                right_count = sum(1 for l in text_lines if l.x0 >= mid_x)
                if left_count >= 2 and right_count >= 2:
                    gutters.append(mid_x)
            i = j
        else:
            i += 1

    return gutters[:3]


def _assign_column(line: TextLine, gutters: List[float], page_width: float) -> int:
    if not gutters:
        return 0
    # Full-width banner spans across columns
    if line.width >= page_width * 0.62 and line.x0 < gutters[0] and line.x1 > gutters[-1]:
        return -1
    cx = (line.x0 + line.x1) / 2.0
    # Use x0 for left-aligned text so wide dish names don't jump columns
    anchor_x = line.x0 if not _PRICE_ONLY_RE.match(line.text.strip()) else cx
    for idx, gx in enumerate(gutters):
        if anchor_x < gx:
            return idx
    return len(gutters)


def _merge_same_row_segments(col_lines: List[TextLine]) -> List[TextLine]:
    """
    Within a single column, pair left-aligned dish names with right-aligned prices
    that sit on the same horizontal baseline.
    """
    if not col_lines:
        return []

    sorted_lines = sorted(col_lines, key=lambda l: (l.y0, l.x0))
    merged: List[TextLine] = []

    for line in sorted_lines:
        if not merged:
            merged.append(line)
            continue

        prev = merged[-1]
        tol = max(6.0, min(prev.height, line.height) * 0.55)
        same_row = abs(line.y_center - prev.y_center) <= tol and line.x0 > prev.x0

        # Do not merge two separate priced items sitting side-by-side in different columns
        prev_has_price = bool(_ENDS_WITH_PRICE_RE.search(prev.text.strip()))
        line_is_price_only = bool(_PRICE_ONLY_RE.match(line.text.strip()))
        if same_row and prev_has_price and not line_is_price_only:
            same_row = False

        if same_row:
            # Combine left and right segments on the same row
            if _PRICE_ONLY_RE.match(line.text.strip()):
                prev.right_aligned_text = line.text.strip()
            prev.text = f"{prev.text}   {line.text}".strip()
            prev.x1 = max(prev.x1, line.x1)
            prev.y0 = min(prev.y0, line.y0)
            prev.y1 = max(prev.y1, line.y1)
            if line.ocr_confidence is not None and prev.ocr_confidence is not None:
                prev.ocr_confidence = round((prev.ocr_confidence + line.ocr_confidence) / 2.0, 3)
        else:
            merged.append(line)

    return merged


def order_page_lines_by_layout(lines: List[TextLine], page_width: float) -> List[TextLine]:
    """
    Detect columns using X-coordinates, split by full-width banners,
    and process each column independently in reading order.
    """
    if not lines:
        return []

    gutters = _detect_column_gutters(lines, page_width)
    if not gutters:
        for l in lines:
            l.column_index = 0
        return _merge_same_row_segments(lines)

    banners: List[TextLine] = []
    col_buckets: dict[int, List[TextLine]] = {}
    for l in lines:
        col_idx = _assign_column(l, gutters, page_width)
        l.column_index = col_idx
        if col_idx == -1:
            banners.append(l)
        else:
            col_buckets.setdefault(col_idx, []).append(l)

    if not banners:
        ordered: List[TextLine] = []
        for col_idx in sorted(col_buckets.keys()):
            ordered.extend(_merge_same_row_segments(col_buckets[col_idx]))
        return ordered

    # Partition vertical bands by full-width banners
    banners.sort(key=lambda b: b.y0)
    ordered = []
    prev_y = -1e9
    for banner in banners:
        # Process all column items above this banner
        for col_idx in sorted(col_buckets.keys()):
            band_lines = [
                l for l in col_buckets[col_idx] if prev_y <= l.y_center < banner.y0
            ]
            ordered.extend(_merge_same_row_segments(band_lines))
        ordered.append(banner)
        prev_y = banner.y1

    # Process remaining column items below the last banner
    for col_idx in sorted(col_buckets.keys()):
        band_lines = [l for l in col_buckets[col_idx] if l.y_center >= prev_y]
        ordered.extend(_merge_same_row_segments(band_lines))

    return ordered
