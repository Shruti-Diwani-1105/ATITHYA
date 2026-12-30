import re
from statistics import median
from typing import Dict, List, Optional

from backend.app.services.menu_import.models import (
    ENDS_WITH_PRICE_RE as _ENDS_WITH_PRICE_RE,
    PRICE_ONLY_RE as _PRICE_ONLY_RE,
    TextLine,
)

_HAS_ALPHA_RE = re.compile(r"[^\W\d_]", re.UNICODE)


def _has_alpha_words(text: str) -> bool:
    return len(_HAS_ALPHA_RE.findall(text or "")) >= 2


def _cluster_horizontal_rows(lines: List[TextLine]) -> List[List[TextLine]]:
    """Group segments sharing the same horizontal baseline into rows sorted left-to-right."""
    if not lines:
        return []
    by_y = sorted(lines, key=lambda l: (l.y_center, l.x0))
    rows: List[List[TextLine]] = []
    for line in by_y:
        if not rows:
            rows.append([line])
            continue
        cur_row = rows[-1]
        ref_yc = sum(item.y_center for item in cur_row) / len(cur_row)
        ref_h = sum(item.height for item in cur_row) / len(cur_row)
        tol = max(6.0, min(ref_h, line.height) * 0.65)
        if abs(line.y_center - ref_yc) <= tol:
            cur_row.append(line)
        else:
            cur_row.sort(key=lambda item: item.x0)
            rows.append([line])
    if rows:
        rows[-1].sort(key=lambda item: item.x0)
    return rows


def _find_gutters_from_lines(
    text_lines: List[TextLine],
    price_lines: List[TextLine],
    page_width: float,
) -> List[float]:
    if len(text_lines) < 4 or page_width <= 0:
        return []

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

                left_lines = [l for l in text_lines if l.x1 <= mid_x and _has_alpha_words(l.text)]
                right_lines = [l for l in text_lines if l.x0 >= mid_x and _has_alpha_words(l.text)]
                if len(left_lines) >= 2 and len(right_lines) >= 2:
                    left_rows = len({round(l.y_center / 10.0) for l in left_lines})
                    right_rows = len({round(l.y_center / 10.0) for l in right_lines})
                    ly0, ly1 = min(l.y0 for l in left_lines), max(l.y1 for l in left_lines)
                    ry0, ry1 = min(l.y0 for l in right_lines), max(l.y1 for l in right_lines)
                    y_overlap = min(ly1, ry1) > max(ly0, ry0)
                    right_has_price = any(_ENDS_WITH_PRICE_RE.search(l.text.strip()) for l in right_lines)
                    if left_rows >= 2 and right_rows >= 2 and (y_overlap or right_has_price):
                        gutters.append(mid_x)
            i = j
        else:
            i += 1

    if not gutters:
        return []

    # Validate that each column slice bounded by consecutive gutters actually contains
    # >= 2 distinct vertical rows of alphabetic non-price text.
    cand_gutters = gutters[:3]
    valid_gutters: List[float] = []
    prev_gx = -1e9
    for idx, gx in enumerate(cand_gutters):
        left_slice = [l for l in text_lines if prev_gx <= l.x0 and l.x1 <= gx and _has_alpha_words(l.text)]
        next_gx = cand_gutters[idx + 1] if idx + 1 < len(cand_gutters) else 1e9
        right_slice = [l for l in text_lines if gx <= l.x0 and l.x1 <= next_gx and _has_alpha_words(l.text)]
        left_rows = len({round(l.y_center / 10.0) for l in left_slice})
        right_rows = len({round(l.y_center / 10.0) for l in right_slice})
        if left_rows >= 2 and right_rows >= 2:
            valid_gutters.append(gx)
            prev_gx = gx

    return valid_gutters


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
    price_lines = [l for l in lines if _PRICE_ONLY_RE.match(l.text.strip())]

    # Exclude short centered unpriced banners when locating inter-column gutters so
    # centered section headers do not bridge and mask the real column whitespace.
    page_center = page_width / 2.0
    non_banner_lines = [
        l for l in text_lines
        if not (
            not _ENDS_WITH_PRICE_RE.search(l.text.strip())
            and l.width < page_width * 0.45
            and abs(((l.x0 + l.x1) / 2.0) - page_center) <= page_width * 0.14
        )
    ]
    if len(non_banner_lines) >= 4:
        gutters = _find_gutters_from_lines(non_banner_lines, price_lines, page_width)
        if gutters:
            return gutters

    return _find_gutters_from_lines(text_lines, price_lines, page_width)


def _assign_column(
    line: TextLine,
    gutters: List[float],
    page_width: float,
    col_x0_by_idx: dict[int, float] | None = None,
) -> int:
    if not gutters:
        return 0
    # Full-width banner spans across columns
    if line.width >= page_width * 0.62 and line.x0 < gutters[0] and line.x1 > gutters[-1]:
        return -1
    txt = line.text.strip()
    is_centered_page = abs(((line.x0 + line.x1) / 2.0) - (page_width / 2.0)) <= page_width * 0.14
    if not _PRICE_ONLY_RE.match(txt) and not _ENDS_WITH_PRICE_RE.search(txt) and is_centered_page:
        if any(line.x0 < gx - 4.0 and line.x1 > gx + 4.0 for gx in gutters):
            return -1
        # Also detect centered banners sitting inside the inter-column gap to the left of the next column's margin
        if col_x0_by_idx:
            for idx, gx in enumerate(gutters):
                next_col_x0 = col_x0_by_idx.get(idx + 1)
                if next_col_x0 is not None and line.x0 < next_col_x0 - 18.0 and line.x1 > gx - 10.0:
                    return -1
    cx = (line.x0 + line.x1) / 2.0
    # Use x0 for left-aligned text so wide dish names don't jump columns
    anchor_x = line.x0 if not _PRICE_ONLY_RE.match(txt) else cx
    for idx, gx in enumerate(gutters):
        if anchor_x < gx:
            return idx
    return len(gutters)


def _merge_same_row_segments(col_lines: List[TextLine]) -> List[TextLine]:
    """
    Within a single column, cluster segments into baseline rows (sorted left-to-right
    regardless of tiny vertical y0 jitter) and pair dish names with right-aligned prices.
    """
    if not col_lines:
        return []

    rows = _cluster_horizontal_rows(col_lines)
    merged: List[TextLine] = []

    for row in rows:
        for line in row:
            if not merged:
                merged.append(line)
                continue

            prev = merged[-1]
            tol = max(6.0, min(prev.height, line.height) * 0.65)
            same_row = abs(line.y_center - prev.y_center) <= tol and line.x0 > prev.x0

            prev_has_price = bool(_ENDS_WITH_PRICE_RE.search(prev.text.strip()))
            line_is_price_only = bool(_PRICE_ONLY_RE.match(line.text.strip()))
            line_is_complete_priced = bool(_ENDS_WITH_PRICE_RE.search(line.text.strip())) and not line_is_price_only
            if same_row and prev_has_price and not line_is_price_only:
                same_row = False
            if same_row and line_is_complete_priced and (line.x0 - prev.x1) >= 30.0:
                same_row = False
            if same_row and not line_is_price_only and prev.font_size >= line.font_size * 1.15:
                same_row = False

            if same_row:
                if line_is_price_only:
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


def _order_region_with_gutters(
    region_lines: List[TextLine],
    gutters: List[float],
    page_width: float,
    col_offset: int = 0,
) -> List[TextLine]:
    # Estimate each column's dominant left margin from priced/body lines before banner detection
    col_x0_samples: dict[int, List[float]] = {}
    for l in region_lines:
        txt = l.text.strip()
        if l.width >= page_width * 0.62 or _PRICE_ONLY_RE.match(txt):
            continue
        prelim_col = len(gutters)
        for idx, gx in enumerate(gutters):
            if l.x0 < gx:
                prelim_col = idx
                break
        if _ENDS_WITH_PRICE_RE.search(txt):
            col_x0_samples.setdefault(prelim_col, []).append(l.x0)
    col_x0_by_idx = {k: min(v) for k, v in col_x0_samples.items() if v}

    banners: List[TextLine] = []
    col_buckets: dict[int, List[TextLine]] = {}
    prelim_assignments: List[tuple[TextLine, int]] = []
    for l in region_lines:
        col_idx = _assign_column(l, gutters, page_width, col_x0_by_idx=col_x0_by_idx)
        prelim_assignments.append((l, col_idx))

    # Re-attach orphan right-edge prices belonging to single-column wide rows that sit
    # above/below multi-column regions on the same page.
    non_price_by_col: dict[int, List[TextLine]] = {}
    for l, col_idx in prelim_assignments:
        if col_idx >= 0 and not _PRICE_ONLY_RE.match(l.text.strip()):
            non_price_by_col.setdefault(col_idx, []).append(l)

    for l, col_idx in prelim_assignments:
        txt = l.text.strip()
        if col_idx > 0 and _PRICE_ONLY_RE.match(txt):
            same_col_has_row = any(
                abs(other.y_center - l.y_center) <= max(6.0, min(other.height, l.height) * 0.65)
                for other in non_price_by_col.get(col_idx, [])
            )
            if not same_col_has_row:
                reassigned: Optional[int] = None
                for left_col in range(col_idx - 1, -1, -1):
                    for cand in non_price_by_col.get(left_col, []):
                        tol = max(6.0, min(cand.height, l.height) * 0.65)
                        if (
                            abs(cand.y_center - l.y_center) <= tol
                            and not _ENDS_WITH_PRICE_RE.search(cand.text.strip())
                            and cand.x1 < l.x0
                        ):
                            blocker = any(
                                abs(other.y_center - l.y_center) <= tol
                                and other.x0 > cand.x1
                                and other.x1 < l.x0
                                for c_other in range(left_col, col_idx + 1)
                                for other in non_price_by_col.get(c_other, [])
                                if other is not cand
                            )
                            if not blocker:
                                reassigned = left_col
                                break
                    if reassigned is not None:
                        break
                if reassigned is not None:
                    col_idx = reassigned

        l.column_index = -1 if col_idx == -1 else (col_idx + col_offset)
        if col_idx == -1:
            banners.append(l)
        else:
            col_buckets.setdefault(col_idx, []).append(l)

    if not banners:
        ordered: List[TextLine] = []
        for col_idx in sorted(col_buckets.keys()):
            ordered.extend(_merge_same_row_segments(col_buckets[col_idx]))
        return ordered

    banners.sort(key=lambda b: b.y0)
    ordered = []
    prev_y = -1e9
    for banner in banners:
        for col_idx in sorted(col_buckets.keys()):
            band_lines = [l for l in col_buckets[col_idx] if prev_y <= l.y_center < banner.y0]
            ordered.extend(_merge_same_row_segments(band_lines))
        ordered.append(banner)
        prev_y = banner.y1

    for col_idx in sorted(col_buckets.keys()):
        band_lines = [l for l in col_buckets[col_idx] if l.y_center >= prev_y]
        ordered.extend(_merge_same_row_segments(band_lines))

    return ordered


def _split_vertical_zones(lines: List[TextLine]) -> List[List[TextLine]]:
    """Split a page into vertical section zones across wide vertical whitespace gaps."""
    rows = _cluster_horizontal_rows(lines)
    if len(rows) < 6:
        return [lines]

    row_ycs = [sum(l.y_center for l in r) / len(r) for r in rows]
    steps = [row_ycs[i + 1] - row_ycs[i] for i in range(len(row_ycs) - 1) if row_ycs[i + 1] > row_ycs[i]]
    if len(steps) < 3:
        return [lines]
    med_step = median(steps)
    gap_thresh = max(20.0, med_step * 1.45)

    zones: List[List[TextLine]] = []
    cur_zone: List[TextLine] = list(rows[0])
    for i in range(1, len(rows)):
        if (row_ycs[i] - row_ycs[i - 1]) >= gap_thresh and len(cur_zone) >= 3:
            zones.append(cur_zone)
            cur_zone = list(rows[i])
        else:
            cur_zone.extend(rows[i])
    if cur_zone:
        zones.append(cur_zone)
    return zones if len(zones) > 1 else [lines]


def order_page_lines_by_layout(lines: List[TextLine], page_width: float) -> List[TextLine]:
    """
    Detect columns using X-coordinates (full-page first, falling back to vertical section zones
    for mixed single+multi-column pages), split by full-width banners, and merge row-aligned prices.
    """
    if not lines:
        return []

    gutters = _detect_column_gutters(lines, page_width)
    if gutters:
        return _order_region_with_gutters(lines, gutters, page_width)

    zones = _split_vertical_zones(lines)
    if len(zones) > 1:
        zone_gutters_list = [_detect_column_gutters(z, page_width) for z in zones]
        if any(zone_gutters_list):
            ordered_all: List[TextLine] = []
            col_cursor = 0
            for zone, z_gutters in zip(zones, zone_gutters_list):
                if z_gutters:
                    ordered_all.extend(
                        _order_region_with_gutters(zone, z_gutters, page_width, col_offset=col_cursor)
                    )
                    col_cursor += len(z_gutters) + 1
                else:
                    for l in zone:
                        l.column_index = col_cursor
                    ordered_all.extend(_merge_same_row_segments(zone))
                    col_cursor += 1
            return ordered_all

    for l in lines:
        l.column_index = 0
    return _merge_same_row_segments(lines)
