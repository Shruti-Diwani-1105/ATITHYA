import re
from statistics import median
from typing import Dict, List, Optional, Tuple

from backend.app.services.menu_import.models import (
    ExtractedCategory,
    ExtractedItem,
    ExtractedVariant,
    PageExtraction,
    TableRegion,
    TextLine,
)

UNCLASSIFIED_CATEGORY = "Unclassified Items"

_CATEGORY_KEYWORDS = {
    "soup", "soups", "starter", "starters", "appetizer", "appetizers",
    "chinese", "punjabi", "gujarati", "south indian", "north indian",
    "main course", "mains", "rice", "biryani", "pulao", "roti", "naan",
    "bread", "breads", "rotis", "beverage", "beverages", "drink", "drinks",
    "cold drinks", "mocktail", "mocktails", "cocktail", "cocktails",
    "dessert", "desserts", "sweet", "sweets", "salad", "salads", "snack",
    "snacks", "combo", "combos", "thali", "tandoor", "tandoori", "chaat",
    "breakfast", "noodles", "pasta", "pizza", "burger", "burgers",
    "sandwich", "sandwiches", "seafood", "sizzler", "sizzlers", "accompaniments",
    "raita", "papad", "dal", "paneer", "curry", "curries", "gravy",
    "specials", "signature", "coffee", "tea", "shake", "shakes", "lassi",
    "juice", "juices", "ice cream", "rolls", "wraps", "momos", "dimsum",
}

_VARIANT_NAMES_RE = re.compile(
    r"^(regular|small|medium|large|xl|half|full|quarter|single|double|family|"
    r"mini|jumbo|king|plate|bowl|cup|glass|mug|pitcher|bottle|can|"
    r"\d+\s*(?:ml|l|g|gm|kg|pc|pcs|pieces?))$",
    re.IGNORECASE,
)

_NON_VEG_RE = re.compile(
    r"\b(non[\s-]*veg|chicken|mutton|fish|prawn|prawns|egg|eggs|lamb|crab|"
    r"seafood|keema|murgh|gosht|meat|pepperoni|bacon|ham|tuna|salmon|shrimp)\b",
    re.IGNORECASE,
)
_VEG_MARKER_RE = re.compile(r"[\[(]\s*(veg|v)\s*[\])]|\bpure\s+veg\b", re.IGNORECASE)
_NON_VEG_MARKER_RE = re.compile(r"[\[(]\s*(non[\s-]*veg|nv)\s*[\])]", re.IGNORECASE)

_SPICE_RE = re.compile(
    r"\b(extra\s+spicy|very\s+spicy|spicy|medium\s+spicy|mild|hot|jain)\b",
    re.IGNORECASE,
)
_SERVING_RE = re.compile(
    r"\b(serves?\s*\d+(?:-\d+)?|\d+\s*(?:pcs|pieces|ml|gm|g|kg))\b",
    re.IGNORECASE,
)
_ITEM_CODE_RE = re.compile(r"^(?:code\s*[:#]?\s*|#)?([A-Z]{0,3}\d{2,4})[\s.):-]+(.+)$")

_NOISE_LINE_RE = re.compile(
    r"^(page\s+\d+(?:\s+of\s+\d+)?|gst(?:in)?\b|fssai\b|phone\b|tel\b|mob\b|"
    r"www\.|http|taxes?\s+extra|govt\.?\s+taxes|all\s+prices\s+in|"
    r"menu\s+card|thank\s+you|visit\s+again)",
    re.IGNORECASE,
)

_PRICE_TOKEN_RE = re.compile(
    r"(?:[\u20b9]|Rs\.?|INR)?\s*(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{1,5}(?:\.\d{1,2})?)\s*(?:/-)?",
    re.IGNORECASE,
)

_LINE_WITH_PRICE_RE = re.compile(
    r"^(?P<name>.+?)\s*(?:[-\u2013\u2014\u00b7.:]+\s*|\t+|\s{2,}|\s+)"
    r"(?P<price_block>(?:[\u20b9]|Rs\.?|INR)?\s*\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?(?:\s*(?:/|-|\|)\s*(?:[\u20b9]|Rs\.?|INR)?\s*\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)*\s*(?:/-)?)$",
    re.IGNORECASE,
)

_STANDALONE_PRICE_RE = re.compile(
    r"^(?:[\u20b9]|Rs\.?|INR)?\s*(?P<price>\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{1,5}(?:\.\d{1,2})?)\s*(?:/-)?$",
    re.IGNORECASE,
)

_VARIANT_PRICE_RE = re.compile(
    r"^(?P<vname>[A-Za-z0-9\s]{2,25}?)\s*[-:\u2013\u2014]+\s*(?:[\u20b9]|Rs\.?|INR)?\s*(?P<price>\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{1,5}(?:\.\d{1,2})?)\s*(?:/-)?$",
    re.IGNORECASE,
)

_INLINE_VARIANT_PAIR_RE = re.compile(
    r"(?P<vname>Regular|Small|Medium|Large|XL|Half|Full|Quarter|Single|Double|\d+\s*(?:ml|l|pcs|pc))\s*[-:\u2013\u2014]?\s*(?:[\u20b9]|Rs\.?|INR)?\s*(?P<price>\d{1,4}(?:\.\d{1,2})?)\s*(?:/-)?",
    re.IGNORECASE,
)

_TABLE_HEADER_WORDS = {
    "item", "dish", "name", "description", "price", "rate", "amount",
    "category", "sr", "no", "code", "half", "full", "regular",
    "small", "medium", "large", "single", "double", "quarter",
}


def _to_rupees_and_paise(raw: str) -> Tuple[Optional[float], Optional[int]]:
    try:
        val = float(raw.replace(",", "").strip())
        if val < 0 or val > 100000:
            return None, None
        paise = int(round(val * 100))
        return round(paise / 100.0, 2), paise
    except (ValueError, TypeError):
        return None, None


def _has_dish_text(value: str) -> bool:
    return len(re.findall(r"[^\W\d_]", value, flags=re.UNICODE)) >= 2


def _looks_like_description(value: str) -> bool:
    text = re.sub(r"\s+", " ", value).strip()
    low = text.casefold()
    if len(text) > 90:
        return True
    if text.endswith(".") and len(text.split()) >= 5:
        return True
    if re.match(r"^(?:a|an|the|fresh|crispy|tender|rich|creamy|spicy|slow-cooked|marinated|served|prepared)\s+", low):
        if len(text.split()) >= 5:
            return True
    words = re.findall(r"[a-z]+", low)
    if len(words) >= 7 and any(
        kw in low
        for kw in ("served with", "prepared in", "cooked in", "made with", "marinated", "topped with", "garnished", "gravy", "spices", "sauce")
    ):
        return True
    return False


def _is_table_header_row(row: List[str]) -> bool:
    tokens = {re.sub(r"[^a-z]", "", c.lower()) for c in row if c.strip()}
    return len(tokens & _TABLE_HEADER_WORDS) >= 2


def _detect_veg_status(category_name: str, dish_name: str, description: str = "") -> Optional[bool]:
    combined = f"{dish_name} {description}"
    if _NON_VEG_MARKER_RE.search(combined) or _NON_VEG_RE.search(f"{category_name} {combined}"):
        return False
    if _VEG_MARKER_RE.search(combined):
        return True
    return True


def _clean_dish_name(raw_name: str) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    name = raw_name.strip(" -\u2013\u2014\u00b7.:\t")
    item_code = None
    code_match = _ITEM_CODE_RE.match(name)
    if code_match and len(code_match.group(2).strip()) >= 3:
        item_code = code_match.group(1).strip()
        name = code_match.group(2).strip()

    spice_match = _SPICE_RE.search(name)
    spice_level = spice_match.group(1).title() if spice_match else None

    serving_match = _SERVING_RE.search(name)
    serving_size = serving_match.group(1).strip() if serving_match else None

    name = _VEG_MARKER_RE.sub("", name)
    name = _NON_VEG_MARKER_RE.sub("", name)
    # Strip trailing isolated veg/non-veg symbol artifacts (e.g. "Corn Bhel O", "Paneer Tikka ●")
    name = re.sub(r"\s+(?:[O\u25cf\u25cb\u25c9\u25ce\u2022]+)$", "", name).strip()
    name = re.sub(r"\s+", " ", name).strip(" -\u2013\u2014\u00b7.:")
    return name, item_code, spice_level, serving_size


def _score_category_heading(
    line: TextLine,
    body_font_size: float,
    gap_before: float,
    next_line: Optional[TextLine],
) -> float:
    text = line.text.strip()
    if not (2 <= len(text) <= 55):
        return 0.0
    if _NOISE_LINE_RE.match(text) or _STANDALONE_PRICE_RE.match(text):
        return 0.0
    if _looks_like_description(text):
        return 0.0
    # A category heading cannot be the very last line with nothing under it
    if next_line is None:
        return 0.0
    # Avoid treating "Dish Name\nDescription\nPrice" title as category
    if next_line and _looks_like_description(next_line.text):
        return 0.1
    if next_line and _STANDALONE_PRICE_RE.match(next_line.text.strip()):
        return 0.05
    if next_line and _VARIANT_PRICE_RE.match(next_line.text.strip()):
        return 0.05

    score = 0.0
    clean = re.sub(r"[^a-zA-Z\s&/]", "", text).strip().lower()
    words = clean.split()
    if not (1 <= len(words) <= 5):
        return 0.0

    # Signal 1: Font size significantly larger than body text
    if body_font_size > 0 and line.font_size >= body_font_size * 1.15:
        score += 0.38
    # Signal 2: Bold formatting
    if line.is_bold:
        score += 0.25
    # Signal 3: Visual separation / whitespace above
    if gap_before >= line.height * 0.85:
        score += 0.15
    # Signal 4: Full-width banner
    if line.column_index == -1:
        score += 0.15
    # Signal 5: Known category vocabulary
    if clean in _CATEGORY_KEYWORDS or any(w in _CATEGORY_KEYWORDS for w in words):
        score += 0.35
    # Signal 6: Context — unpriced short line immediately followed by a priced dish line
    if next_line and _LINE_WITH_PRICE_RE.match(next_line.text.strip()):
        score += 0.15
    # Signal 7: All-caps or Title Case short phrase (weak signal on its own)
    if text.isupper() and len(words) <= 3:
        score += 0.12

    return min(0.99, round(score, 3))


def _format_category_name(raw: str) -> str:
    cleaned = re.sub(
        r"^(category\s*:|[-\u2013\u2014*#]+\s*)|(\s*[-\u2013\u2014*#]+)$",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    if cleaned.isupper():
        return cleaned.title()
    return cleaned


def _compute_confidence(
    source: str,
    ocr_conf: Optional[float],
    name_ok: bool,
    price_conf: float,
    cat_conf: float,
) -> Tuple[float, float]:
    base_source = 0.96 if source == "digital" else max(0.45, min(0.92, ocr_conf or 0.75))
    name_conf = round(base_source * (1.0 if name_ok else 0.5), 3)
    if price_conf > 0:
        overall = round(0.45 * name_conf + 0.35 * price_conf + 0.20 * cat_conf, 3)
    else:
        overall = round(0.55 * name_conf + 0.45 * cat_conf * 0.6, 3)
    return name_conf, overall


def _parse_table_region(
    table: TableRegion,
    current_category: str,
    current_cat_conf: float,
    page_number: int,
) -> Tuple[List[ExtractedItem], str, float]:
    items: List[ExtractedItem] = []
    cat = current_category
    cat_conf = current_cat_conf

    variant_headers: List[str] = []
    for row_idx, row in enumerate(table.rows):
        non_empty = [c for c in row if c.strip()]
        if not non_empty:
            continue
        if row_idx == 0 and _is_table_header_row(row):
            # Capture column headers for multi-price tables (e.g. Dish | Half | Full)
            if len(row) >= 3:
                variant_headers = [c.strip() for c in row[1:]]
            continue
        if len(non_empty) == 1 and not _PRICE_TOKEN_RE.search(non_empty[0]):
            cat = _format_category_name(non_empty[0])
            cat_conf = 0.88
            continue

        name_cell = row[0].strip()
        if not _has_dish_text(name_cell):
            continue

        clean_name, item_code, spice, serving = _clean_dish_name(name_cell)
        desc_cell: Optional[str] = None
        variants: List[ExtractedVariant] = []
        price_rupees: Optional[float] = None
        price_paise: Optional[int] = None

        for col_idx, cell in enumerate(row[1:], start=1):
            if not cell:
                continue
            pm = _STANDALONE_PRICE_RE.match(cell)
            if pm:
                r, p = _to_rupees_and_paise(pm.group("price"))
                if r is not None and p is not None:
                    if variant_headers and col_idx - 1 < len(variant_headers):
                        vname = variant_headers[col_idx - 1]
                        if vname.lower() not in ("price", "rate", "amount"):
                            variants.append(ExtractedVariant(vname, r, p))
                    if price_paise is None:
                        price_rupees, price_paise = r, p
            elif _looks_like_description(cell) or (len(cell) > 12 and not _PRICE_TOKEN_RE.search(cell)):
                desc_cell = cell

        if variants and price_paise is None:
            price_rupees = variants[0].price_rupees
            price_paise = variants[0].price_paise

        flags: List[str] = []
        price_conf = 0.96 if price_paise is not None else 0.0
        if price_paise is None:
            flags.append("missing_price")
        is_unclassified = cat == UNCLASSIFIED_CATEGORY
        if is_unclassified:
            flags.append("unclassified_category")

        name_conf, overall = _compute_confidence("digital", None, True, price_conf, cat_conf)
        items.append(
            ExtractedItem(
                name=clean_name,
                description=desc_cell,
                price_rupees=price_rupees,
                price_paise=price_paise,
                category_name=cat,
                is_unclassified=is_unclassified,
                is_veg=_detect_veg_status(cat, clean_name, desc_cell or ""),
                spice_level=spice,
                serving_size=serving,
                item_code=item_code,
                variants=variants,
                source_page=page_number,
                confidence=overall,
                name_confidence=name_conf,
                price_confidence=price_conf,
                category_confidence=cat_conf,
                validation_flags=flags,
            )
        )
    return items, cat, cat_conf


def parse_ordered_pages(pages: List[PageExtraction]) -> List[ExtractedCategory]:
    """Parse layout-ordered pages into categories, dishes, descriptions, prices, and variants."""
    categories_map: Dict[str, ExtractedCategory] = {}
    current_category = UNCLASSIFIED_CATEGORY
    current_cat_conf = 0.35

    def get_or_create_category(name: str, conf: float, page_num: int) -> ExtractedCategory:
        key = name.strip().casefold()
        if key not in categories_map:
            categories_map[key] = ExtractedCategory(
                name=name.strip(),
                confidence=conf,
                source_page=page_num,
                is_unclassified=(name.strip() == UNCLASSIFIED_CATEGORY),
            )
        return categories_map[key]

    for page in pages:
        if page.extraction_status == "failed":
            continue

        # 1. Process detected tables first (excluding lines inside table bboxes)
        table_bboxes = [(t.x0, t.y0, t.x1, t.y1) for t in page.tables]
        for tbl in page.tables:
            tbl_items, current_category, current_cat_conf = _parse_table_region(
                tbl, current_category, current_cat_conf, page.page_number
            )
            for item in tbl_items:
                cat_obj = get_or_create_category(item.category_name, item.category_confidence, page.page_number)
                cat_obj.items.append(item)

        def inside_table(line: TextLine) -> bool:
            for bx0, by0, bx1, by1 in table_bboxes:
                if line.x0 >= bx0 - 10 and line.x1 <= bx1 + 10 and line.y_center >= by0 - 10 and line.y_center <= by1 + 10:
                    return True
            return False

        lines = [l for l in page.lines if not inside_table(l)]
        if not lines:
            continue

        # Compute median font size for this page
        priced_sizes = [
            l.font_size for l in lines
            if _LINE_WITH_PRICE_RE.match(l.text) or _STANDALONE_PRICE_RE.match(l.text)
        ]
        body_font_size = median(priced_sizes) if priced_sizes else median([l.font_size for l in lines])

        pending_dish: Optional[Tuple[str, TextLine, Optional[str]]] = None  # (name, line, desc)
        last_item: Optional[ExtractedItem] = None

        for idx, line in enumerate(lines):
            text = line.text.strip()
            if len(text) < 2 or _NOISE_LINE_RE.match(text):
                continue
            if re.fullmatch(r"[-\u2013\u2014=_*.\s]+", text):
                continue

            prev_line = lines[idx - 1] if idx > 0 else None
            next_line = lines[idx + 1] if idx + 1 < len(lines) else None
            gap_before = (
                (line.y0 - prev_line.y1)
                if (prev_line and prev_line.column_index == line.column_index and line.y0 >= prev_line.y1)
                else line.height
            )

            # A. Variant price line belonging to the immediately preceding dish or pending dish
            var_match = _VARIANT_PRICE_RE.match(text)
            if var_match and _VARIANT_NAMES_RE.match(var_match.group("vname").strip()):
                vname = var_match.group("vname").strip().title()
                vr, vp = _to_rupees_and_paise(var_match.group("price"))
                if vr is not None and vp is not None:
                    if pending_dish is not None:
                        p_name, p_line, p_desc = pending_dish
                        clean_name, code, spice, serving = _clean_dish_name(p_name)
                        is_unclass = current_category == UNCLASSIFIED_CATEGORY
                        flags = ["unclassified_category"] if is_unclass else []
                        nc, oc = _compute_confidence(p_line.source, p_line.ocr_confidence, True, 0.90, current_cat_conf)
                        new_item = ExtractedItem(
                            name=clean_name,
                            description=p_desc,
                            price_rupees=vr,
                            price_paise=vp,
                            category_name=current_category,
                            is_unclassified=is_unclass,
                            is_veg=_detect_veg_status(current_category, clean_name, p_desc or ""),
                            spice_level=spice,
                            serving_size=serving,
                            item_code=code,
                            variants=[ExtractedVariant(vname, vr, vp)],
                            source_page=page.page_number,
                            confidence=oc,
                            name_confidence=nc,
                            price_confidence=0.90,
                            category_confidence=current_cat_conf,
                            validation_flags=flags,
                        )
                        get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                        last_item = new_item
                        pending_dish = None
                        continue
                    elif last_item is not None:
                        last_item.variants.append(ExtractedVariant(vname, vr, vp))
                        if last_item.price_paise is None:
                            last_item.price_rupees = vr
                            last_item.price_paise = vp
                            last_item.price_confidence = 0.90
                            if "missing_price" in last_item.validation_flags:
                                last_item.validation_flags.remove("missing_price")
                        continue

            # B. Standalone price on its own line (for pending_dish)
            standalone = _STANDALONE_PRICE_RE.match(text)
            if standalone and pending_dish is not None:
                pr, pp = _to_rupees_and_paise(standalone.group("price"))
                p_name, p_line, p_desc = pending_dish
                if pr is not None and pp is not None and _has_dish_text(p_name):
                    clean_name, code, spice, serving = _clean_dish_name(p_name)
                    is_unclass = current_category == UNCLASSIFIED_CATEGORY
                    flags = ["unclassified_category"] if is_unclass else []
                    nc, oc = _compute_confidence(p_line.source, p_line.ocr_confidence, True, 0.90, current_cat_conf)
                    new_item = ExtractedItem(
                        name=clean_name,
                        description=p_desc,
                        price_rupees=pr,
                        price_paise=pp,
                        category_name=current_category,
                        is_unclassified=is_unclass,
                        is_veg=_detect_veg_status(current_category, clean_name, p_desc or ""),
                        spice_level=spice,
                        serving_size=serving,
                        item_code=code,
                        source_page=page.page_number,
                        confidence=oc,
                        name_confidence=nc,
                        price_confidence=0.90,
                        category_confidence=current_cat_conf,
                        validation_flags=flags,
                    )
                    get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                    last_item = new_item
                pending_dish = None
                continue

            # C. Line containing dish name + price (including inline variants like "Half 160 / Full 280")
            price_line = _LINE_WITH_PRICE_RE.match(text)
            if price_line:
                raw_name = price_line.group("name").strip()
                price_block = price_line.group("price_block").strip()

                # Check inline variants inside the full line
                inline_vars: List[ExtractedVariant] = []
                first_var_match = None
                for vm in _INLINE_VARIANT_PAIR_RE.finditer(text):
                    if first_var_match is None:
                        first_var_match = vm
                    vr, vp = _to_rupees_and_paise(vm.group("price"))
                    if vr is not None and vp is not None:
                        inline_vars.append(ExtractedVariant(vm.group("vname").strip().title(), vr, vp))

                # Extract all numbers from price_block
                nums = [_to_rupees_and_paise(m.group(1)) for m in _PRICE_TOKEN_RE.finditer(price_block)]
                valid_nums = [(r, p) for r, p in nums if r is not None and p is not None]

                if valid_nums:
                    # If raw_name looks like a description and we had a pending_dish, attach to pending_dish
                    desc_text: Optional[str] = None
                    if _looks_like_description(raw_name) and pending_dish is not None:
                        desc_text = raw_name
                        raw_name = pending_dish[0]
                    elif pending_dish is not None and not _has_dish_text(raw_name):
                        raw_name = pending_dish[0]

                    pending_dish = None
                    if _has_dish_text(raw_name):
                        # Strip inline variant text from name if inline_vars matched
                        if inline_vars and first_var_match is not None:
                            prefix = text[: first_var_match.start()].strip(" ()-/|:,")
                            if _has_dish_text(prefix):
                                raw_name = prefix
                            else:
                                raw_name = _INLINE_VARIANT_PAIR_RE.sub("", raw_name).strip(" ()-/|:,")
                        clean_name, code, spice, serving = _clean_dish_name(raw_name)
                        pr, pp = valid_nums[0]
                        if len(valid_nums) >= 2 and not inline_vars:
                            # E.g. "Paneer Tikka 160 / 280" -> Half / Full
                            inline_vars = [
                                ExtractedVariant("Half", valid_nums[0][0], valid_nums[0][1]),
                                ExtractedVariant("Full", valid_nums[1][0], valid_nums[1][1]),
                            ]
                        is_unclass = current_category == UNCLASSIFIED_CATEGORY
                        flags = ["unclassified_category"] if is_unclass else []
                        nc, oc = _compute_confidence(line.source, line.ocr_confidence, True, 0.95, current_cat_conf)
                        new_item = ExtractedItem(
                            name=clean_name,
                            description=desc_text,
                            price_rupees=pr,
                            price_paise=pp,
                            category_name=current_category,
                            is_unclassified=is_unclass,
                            is_veg=_detect_veg_status(current_category, clean_name, desc_text or ""),
                            spice_level=spice,
                            serving_size=serving,
                            item_code=code,
                            variants=inline_vars,
                            source_page=page.page_number,
                            confidence=oc,
                            name_confidence=nc,
                            price_confidence=0.95,
                            category_confidence=current_cat_conf,
                            validation_flags=flags,
                        )
                        get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                        last_item = new_item
                        continue

            # D. Description line (attach to pending_dish or last_item; never treat as dish/category)
            if _looks_like_description(text):
                if pending_dish is not None:
                    p_name, p_line, p_desc = pending_dish
                    combined_desc = f"{p_desc} {text}".strip() if p_desc else text
                    pending_dish = (p_name, p_line, combined_desc)
                elif last_item is not None:
                    last_item.description = f"{last_item.description} {text}".strip() if last_item.description else text
                continue

            # E. Unpriced line: decide if it is a Category Heading or an unpriced Dish Name
            heading_score = _score_category_heading(line, body_font_size, gap_before, next_line)
            if heading_score >= 0.45:
                # Flush any previous unpriced pending_dish as a missing-price item before switching category
                if pending_dish is not None:
                    p_name, p_line, p_desc = pending_dish
                    if _has_dish_text(p_name):
                        clean_name, code, spice, serving = _clean_dish_name(p_name)
                        flags = ["missing_price"]
                        if current_category == UNCLASSIFIED_CATEGORY:
                            flags.append("unclassified_category")
                        nc, oc = _compute_confidence(p_line.source, p_line.ocr_confidence, True, 0.0, current_cat_conf)
                        item = ExtractedItem(
                            name=clean_name,
                            description=p_desc,
                            price_rupees=None,
                            price_paise=None,
                            category_name=current_category,
                            is_unclassified=(current_category == UNCLASSIFIED_CATEGORY),
                            is_veg=_detect_veg_status(current_category, clean_name, p_desc or ""),
                            spice_level=spice,
                            serving_size=serving,
                            item_code=code,
                            source_page=page.page_number,
                            confidence=oc,
                            name_confidence=nc,
                            price_confidence=0.0,
                            category_confidence=current_cat_conf,
                            validation_flags=flags,
                        )
                        get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(item)
                    pending_dish = None

                current_category = _format_category_name(text)
                current_cat_conf = heading_score
                get_or_create_category(current_category, current_cat_conf, page.page_number)
                last_item = None
                continue

            # Otherwise, treat as a pending dish (may be followed by description, price, or variants)
            if pending_dish is not None:
                # Previous pending dish had no price and no description -> flush as missing_price item
                p_name, p_line, p_desc = pending_dish
                if _has_dish_text(p_name):
                    clean_name, code, spice, serving = _clean_dish_name(p_name)
                    flags = ["missing_price"]
                    if current_category == UNCLASSIFIED_CATEGORY:
                        flags.append("unclassified_category")
                    nc, oc = _compute_confidence(p_line.source, p_line.ocr_confidence, True, 0.0, current_cat_conf)
                    item = ExtractedItem(
                        name=clean_name,
                        description=p_desc,
                        price_rupees=None,
                        price_paise=None,
                        category_name=current_category,
                        is_unclassified=(current_category == UNCLASSIFIED_CATEGORY),
                        is_veg=_detect_veg_status(current_category, clean_name, p_desc or ""),
                        spice_level=spice,
                        serving_size=serving,
                        item_code=code,
                        source_page=page.page_number,
                        confidence=oc,
                        name_confidence=nc,
                        price_confidence=0.0,
                        category_confidence=current_cat_conf,
                        validation_flags=flags,
                    )
                    get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(item)
                    last_item = item
            pending_dish = (text, line, None)

        # Flush trailing pending_dish at end of page
        if pending_dish is not None:
            p_name, p_line, p_desc = pending_dish
            if _has_dish_text(p_name):
                clean_name, code, spice, serving = _clean_dish_name(p_name)
                flags = ["missing_price"]
                if current_category == UNCLASSIFIED_CATEGORY:
                    flags.append("unclassified_category")
                nc, oc = _compute_confidence(p_line.source, p_line.ocr_confidence, True, 0.0, current_cat_conf)
                item = ExtractedItem(
                    name=clean_name,
                    description=p_desc,
                    price_rupees=None,
                    price_paise=None,
                    category_name=current_category,
                    is_unclassified=(current_category == UNCLASSIFIED_CATEGORY),
                    is_veg=_detect_veg_status(current_category, clean_name, p_desc or ""),
                    spice_level=spice,
                    serving_size=serving,
                    item_code=code,
                    source_page=page.page_number,
                    confidence=oc,
                    name_confidence=nc,
                    price_confidence=0.0,
                    category_confidence=current_cat_conf,
                    validation_flags=flags,
                )
                get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(item)

    # Filter out empty categories except if all categories are empty
    return [c for c in categories_map.values() if c.items]
