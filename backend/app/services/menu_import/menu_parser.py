import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from statistics import median
from typing import Dict, List, Optional, Tuple

from backend.app.services.menu_import.models import (
    CURRENCY_PREFIX_RE_STR,
    CURRENCY_SUFFIX_RE_STR,
    NUMBER_TOKEN_RE_STR,
    PRICE_ONLY_RE,
    PRICE_TERMINATOR_RE_STR,
    ExtractedCategory,
    ExtractedItem,
    ExtractedVariant,
    PageExtraction,
    TableRegion,
    TextLine,
)

UNCLASSIFIED_CATEGORY = "Unclassified Items"
CONFIDENT_HEADING_THRESHOLD = 0.55
UNCERTAIN_HEADING_THRESHOLD = 0.38

_VARIANT_NAMES_RE = re.compile(
    r"^(?:regular|small|medium|large|xl|xxl|half|full|quarter|single|double|triple|"
    r"family|mini|jumbo|king|tall|grande|venti|short|kids|sharing|"
    r"half\s+plate|full\s+plate|plate|bowl|cup|glass|mug|pint|pitcher|pot|bottle|can|"
    r"\d+\s*(?:ml|l|ltr|g|gm|kg|pc|pcs|pieces?|scoops?|slices?))$",
    re.IGNORECASE,
)

_NON_VEG_RE = re.compile(
    r"\b(non[\s-]*veg|chicken|mutton|fish|prawn|prawns|egg|eggs|lamb|crab|"
    r"seafood|keema|murgh|gosht|meat|pepperoni|bacon|ham|tuna|salmon|shrimp|"
    r"beef|pork|duck|turkey|venison|calamari|octopus|lobster|oyster|sausage|salami|prosciutto|anchovy|anchovies)\b",
    re.IGNORECASE,
)
_VEG_MARKER_RE = re.compile(r"[\[(]\s*(veg|v)\s*[\])]|\bpure\s+veg\b", re.IGNORECASE)
_VEG_EVIDENCE_RE = re.compile(
    r"[\[(]\s*(veg|v)\s*[\])]|\b(pure\s+veg|veg|vegetarian|vegan|jain|paneer|tofu|soya)\b",
    re.IGNORECASE,
)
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
    r"^(?:page\s+\d+(?:\s+of\s+\d+)?|gst(?:in)?\b|fssai\b|phone\b|tel\b|mob\b|"
    r"www\.|https?://|taxes?\s+extra|govt\.?\s+taxes|all\s+prices\s+in|"
    r"(?:our\s+)?(?:food\s+|restaurant\s+|hotel\s+)?menu(?:\s+card)?|"
    r"thank\s+you|visit\s+again|"
    r"[oO●○◉◎*]?\s*can\s+be\s+made\s+jain\b.*|\*+\s*jain\s+preparation\b.*|"
    r"we\s+(?:levy|charge|are\s+open|have\s+no)\b.*|"
    r"do\s+check\s+out\s+our\b.*|that\s+are\s+available\s+in\b.*)$",
    re.IGNORECASE,
)

_NON_DISH_NUM_LABELS = {
    "since", "est", "est.", "established", "serves", "serving",
    "code", "table", "floor", "sector", "room", "flat", "part", "combo",
}

_MARKET_PRICE_RE = re.compile(
    r"^(?P<name>.+?)\s*(?:[-\u2013\u2014\u00b7.:]+\s*|\t+|\s{2,})"
    r"(?:market\s+price|m\.?\s*p\.?|as\s+per\s+(?:weight|season)|seasonal|on\s+request|q\.?\s*s\.?)$",
    re.IGNORECASE,
)

_PRICE_TOKEN_RE = re.compile(
    rf"(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<num>{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}",
    re.IGNORECASE,
)

_SINGLE_PRICE_ITEM_RE_STR = (
    rf"(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?:{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}"
)
_MULTI_PRICE_BLOCK_RE_STR = (
    rf"(?:{_SINGLE_PRICE_ITEM_RE_STR}"
    rf"(?:\s*(?:/|-|\||\u2022)\s*{_SINGLE_PRICE_ITEM_RE_STR}|\s{{2,}}{_SINGLE_PRICE_ITEM_RE_STR})*)"
)

_STRONG_SEP_LINE_WITH_PRICE_RE = re.compile(
    rf"^(?P<name>.+?)\s*(?P<sep>[-\u2013\u2014\u00b7:]+(?=\s|\d)|\.{{2,}}|\.\s+|\t+|\s{{2,}})\s*"
    rf"(?P<price_block>{_MULTI_PRICE_BLOCK_RE_STR})\)?$",
    re.IGNORECASE,
)
_SINGLE_SPACE_LINE_WITH_PRICE_RE = re.compile(
    rf"^(?P<name>.+?)\s+(?P<price_block>{_MULTI_PRICE_BLOCK_RE_STR})\)?$",
    re.IGNORECASE,
)

_STANDALONE_PRICE_RE = PRICE_ONLY_RE

_VARIANT_SEP_PRICE_RE = re.compile(
    rf"^(?P<vname>[^\W\d_][\w\s()/]{{1,26}}?|\d+\s*(?:ml|l|ltr|g|gm|kg|pc|pcs|pieces?))\s*"
    rf"[-:\u2013\u2014]+\s*"
    rf"(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<price>{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}$",
    re.IGNORECASE | re.UNICODE,
)
_VARIANT_SPACE_PRICE_RE = re.compile(
    rf"^(?P<vname>[^\W\d_][\w\s()/]{{1,26}}?|\d+\s*(?:ml|l|ltr|g|gm|kg|pc|pcs|pieces?))\s+"
    rf"(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<price>{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}$",
    re.IGNORECASE | re.UNICODE,
)

_INLINE_VARIANT_PAIR_RE = re.compile(
    rf"(?P<vname>Regular|Small|Medium|Large|Family|Mini|Jumbo|King|XL|XXL|Half\s+Plate|Full\s+Plate|Half|Full|Quarter|"
    rf"Single|Double|Triple|Tall|Grande|Venti|Cup|Mug|Glass|Pitcher|Bottle|Pot|"
    rf"\d+\s*(?:ml|l|ltr|pcs|pc|pieces?|gm|g|kg))\s*[-:\u2013\u2014]?\s*"
    rf"(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<price>{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}",
    re.IGNORECASE,
)

_TABLE_HEADER_WORDS = {
    "item", "items", "dish", "dishes", "name", "description", "price", "rate",
    "amount", "category", "sr", "no", "code", "particulars", "half", "full",
    "regular", "small", "medium", "large", "xl", "xxl", "single", "double",
    "quarter", "glass", "bottle", "cup", "mug", "pitcher", "plate",
}

_EXPLICIT_HEADING_MARKER_RE = re.compile(
    r"^(?:category\s*:|[-\u2013\u2014*=+#\[({]{2,}|[-\u2013\u2014*=+#\[]\s*).*$|^.+:$",
    re.IGNORECASE,
)
_PORTION_PARENS_RE = re.compile(
    r"\(\s*(?:\d+\s*(?:pcs?|pieces?|ml|l|gm|g|kg)|serves?\s*\d+(?:-\d+)?)\s*\)$",
    re.IGNORECASE,
)

# Precompiled regexes for hot per-line parsing paths
_ALPHA_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_ALPHA_CHAR_RE = re.compile(r"[^\W\d_]", re.UNICODE)
_EURO_DEC_RE = re.compile(r"\d{1,4},\d{2}")
_FONT_SUFFIX_RE = re.compile(
    r"(?:Bold|Italic|Oblique|Regular|Medium|SemiBold|Light|Black)$", re.IGNORECASE
)
_FONT_SPLIT_RE = re.compile(r"[-+,]")
_WS_RE = re.compile(r"\s+")
_ISO_LEAD_RE = re.compile(r"^(?-i:[A-Z]{2,3})\s+\d")
_HAS_CURRENCY_OR_DEC_RE = re.compile(
    rf"({CURRENCY_PREFIX_RE_STR}|{CURRENCY_SUFFIX_RE_STR}|[.,]\d|/-|\.-)",
    re.IGNORECASE,
)
_BORDERLESS_SPLIT_RE = re.compile(r"\s{2,}|\t+|\s*\|\s*")
_NON_WORD_CLEAN_RE = re.compile(r"[^\w]")
_TRAILING_SYM_RE = re.compile(
    r"(?:\s+(?:[oO●○◉◎•]+(?:\s*\.{1,3})?|\.{2,})|(?<=[\w)])\s*\.{2,})$"
)
_CAT_TRIM_RE = re.compile(
    r"^(?:category\s*:|[-\u2013\u2014*#=+\[]+\s*)|(\s*[-\u2013\u2014*#=+\]:]+)$",
    re.IGNORECASE,
)
_CONTD_BRACKET_RE = re.compile(
    r"\s*[\[(]\s*(?:contd\.?|continued|cont\.?)\s*[\])]\s*$",
    re.IGNORECASE,
)
_CONTD_END_RE = re.compile(r"\s+contd\.?$", re.IGNORECASE)


@dataclass
class _PageProfile:
    body_font_size: float
    dish_bold_ratio: float
    dish_caps_ratio: float
    dominant_dish_color: int
    dish_color_consistency: float
    dominant_dish_font: str
    dish_font_consistency: float
    median_item_gap: float
    col_bounds: Dict[int, Tuple[float, float]] = field(default_factory=dict)
    col_dish_x0: Dict[int, float] = field(default_factory=dict)
    has_visual_hierarchy: bool = False
    has_larger_heading_tier: bool = False
    larger_heading_min_size: float = 0.0
    doc_has_visual_hierarchy: bool = False


def _base_font_name(font_name: str) -> str:
    if not font_name:
        return ""
    cleaned = _FONT_SPLIT_RE.split(font_name, maxsplit=1)[0]
    return _FONT_SUFFIX_RE.sub("", cleaned).strip().lower()


@lru_cache(maxsize=4096)
def _extract_alpha_words(text: str) -> Tuple[str, ...]:
    return tuple(_ALPHA_WORD_RE.findall(text or ""))


def _is_all_caps_text(text: str) -> bool:
    letters = [ch for ch in (text or "") if ch.isalpha()]
    if len(letters) < 2:
        return False
    # Ignore scripts without upper/lower distinction (Devanagari, CJK, Arabic, etc.)
    cased = [ch for ch in letters if ch.lower() != ch.upper()]
    if len(cased) < 2:
        return False
    return all(ch.isupper() for ch in cased)


def _ends_with_english_plural(word: str) -> bool:
    low = (word or "").lower()
    if len(low) < 4 or not low.isascii():
        return False
    if not low.endswith("s"):
        return False
    if low.endswith(("ss", "us", "is", "as", "os")):
        return False
    return True


def _to_rupees_and_paise(raw: str) -> Tuple[Optional[float], Optional[int]]:
    try:
        cleaned = raw.strip()
        if _EURO_DEC_RE.fullmatch(cleaned):
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
        val = float(cleaned)
        if val < 0 or val > 100000:
            return None, None
        paise = int(round(val * 100))
        return round(paise / 100.0, 2), paise
    except (ValueError, TypeError):
        return None, None


@lru_cache(maxsize=4096)
def _has_dish_text(value: str) -> bool:
    return len(_ALPHA_CHAR_RE.findall(value)) >= 2


@lru_cache(maxsize=4096)
def _match_variant_price(text: str) -> Optional[re.Match]:
    stripped = text.strip()
    m = _VARIANT_SEP_PRICE_RE.match(stripped)
    if m and _VARIANT_NAMES_RE.match(m.group("vname").strip()):
        return m
    m2 = _VARIANT_SPACE_PRICE_RE.match(stripped)
    if m2 and _VARIANT_NAMES_RE.match(m2.group("vname").strip()):
        return m2
    return None


_SURCHARGE_EXTRA_RE = re.compile(
    rf"^(?P<name>.+?)\s+(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<price>{NUMBER_TOKEN_RE_STR})\s*onwards$",
    re.IGNORECASE,
)
_SURCHARGE_NOTE_RE = re.compile(
    rf"^(?P<name>.+?)\s+(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<price>{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*(?:/-)?\s+extra\.?$",
    re.IGNORECASE,
)
_PAREN_VARIANT_RE = re.compile(r"\(([^()]{3,60})\)\s*$")


def _infer_inline_variant_labels(raw_name: str, price_count: int) -> Optional[List[str]]:
    if price_count < 2:
        return None
    m = _PAREN_VARIANT_RE.search(raw_name.strip())
    if not m:
        return None
    parts = [p.strip() for p in m.group(1).split("/") if p.strip()]
    if len(parts) == price_count and all(len(p) <= 24 for p in parts):
        return parts
    return None


@lru_cache(maxsize=4096)
def _match_line_with_price(text: str) -> Optional[Tuple[str, str, bool]]:
    """
    Match a line ending with one or more prices, returning (raw_name, price_block, strong_sep).
    Protects uppercase dish suffixes (e.g. 'CHICKEN BBQ 180') and bare label-number pairs
    ('Combo 1', 'Serves 2') from being mistaken for currencies or prices.
    """
    stripped = text.strip()
    m = _STRONG_SEP_LINE_WITH_PRICE_RE.match(stripped)
    if m:
        name = m.group("name").strip()
        price_block = m.group("price_block").strip()
        if _has_dish_text(name):
            return name, price_block, True

    m2 = _SINGLE_SPACE_LINE_WITH_PRICE_RE.match(stripped)
    if not m2:
        m_ext = _SURCHARGE_EXTRA_RE.match(stripped)
        if m_ext and _has_dish_text(m_ext.group("name")):
            return f"{m_ext.group('name').strip()} (Extra)", m_ext.group("price").strip(), True
        return None
    name = m2.group("name").strip()
    price_block = m2.group("price_block").strip()
    if not _has_dish_text(name):
        return None

    # Guard against "CHICKEN BBQ 180" where an ALL-CAPS word is misread as an ISO currency prefix
    iso_lead = _ISO_LEAD_RE.match(price_block)
    if iso_lead and _is_all_caps_text(name):
        return None

    # Guard against single-space non-dish labels like "Serves 2", "Since 1998", "Combo 1"
    name_low = name.casefold().strip()
    if name_low in _NON_DISH_NUM_LABELS:
        return None

    # Guard against bare single-space integers < 10 without currency/decimal/terminator
    has_currency_or_decimal = bool(_HAS_CURRENCY_OR_DEC_RE.search(price_block))
    if not has_currency_or_decimal:
        nums = [_to_rupees_and_paise(tok.group("num"))[0] for tok in _PRICE_TOKEN_RE.finditer(price_block)]
        if len(nums) == 1 and nums[0] is not None and nums[0] < 10:
            return None

    return name, price_block, False


def _looks_like_description(
    value: str,
    line: Optional[TextLine] = None,
    prev_line: Optional[TextLine] = None,
) -> bool:
    if line is not None and _is_line_priced(line):
        return False
    text = _WS_RE.sub(" ", value).strip()
    if not text:
        return False
    if len(text) > 85:
        return True

    words = _extract_alpha_words(text)
    if not words:
        return False

    # Parenthetical multi-word note (e.g. "(Served with mint chutney)", "(2 Sweets Limited)")
    if text.startswith("(") and text.endswith(")") and (len(words) >= 4 or (len(words) >= 2 and any(ch.isdigit() for ch in text))):
        return True

    # Sentence ending with period: strip OCR symbol noise like "o." first and avoid flagging Title Case dishes
    cleaned_sentence = _TRAILING_SYM_RE.sub("", text).strip()
    if cleaned_sentence.endswith(".") and not cleaned_sentence.lower().endswith(("rs.", "no.", "dr.", "st.")):
        interior_lower = sum(
            1 for w in words[1:] if len(w) >= 3 and w[0].lower() != w[0].upper() and w[0].islower()
        )
        if len(words) >= 5 and interior_lower >= 2:
            return True

    # Starts lowercase (wrapped continuation or ingredient note)
    alpha_chars = [c for c in text if c.isalpha()]
    if alpha_chars and alpha_chars[0].islower() and len(words) >= 3:
        return True

    # Comma-separated ingredient lists (e.g. "Cottage cheese, bell peppers, onions")
    if text.count(",") >= 2 and len(words) >= 5:
        return True

    # Sentence-case multi-word line: mostly lowercase words after the first word
    cased_tail = [w for w in words[1:] if w[0].lower() != w[0].upper()]
    if cased_tail:
        lower_tail = sum(1 for w in cased_tail if w[0].islower())
        ratio_tail = lower_tail / len(cased_tail)
        if len(words) >= 6 and ratio_tail >= 0.5:
            return True
        if len(words) >= 4 and ratio_tail >= 0.65 and not _is_all_caps_text(text):
            # Short 4-5 word ingredient/style notes ("Spinach cooked with cottage cheese", "Red lentils prepared Gujarati style")
            if words[0].lower() in {"a", "an", "the"} or lower_tail >= 3:
                return True
        if (
            len(words) >= 4
            and line is not None
            and prev_line is not None
            and line.column_index == prev_line.column_index
            and _is_line_priced(prev_line)
            and (line.y0 - prev_line.y0) <= max(20.0, line.height * 2.3)
            and words[0].lower() in {"a", "an", "the"}
            and lower_tail >= 2
        ):
            return True

    # Typographic hint relative to immediately preceding line in same column
    if line is not None and prev_line is not None and line.column_index == prev_line.column_index:
        if line.is_italic and not prev_line.is_italic and len(words) >= 3:
            return True
        if prev_line.font_size > 0 and line.font_size < prev_line.font_size * 0.90 and len(words) >= 4:
            return True

    return False


def _extract_borderless_variant_headers(text: str) -> Optional[List[str]]:
    """Detect standalone borderless table header rows such as 'Half   Full' or 'Item   Regular   Large'."""
    parts = [p.strip() for p in _BORDERLESS_SPLIT_RE.split(text.strip()) if p.strip()]
    if len(parts) < 2:
        tokens = text.strip().split()
        if len(tokens) >= 2 and all(
            t.lower() in _TABLE_HEADER_WORDS or _VARIANT_NAMES_RE.match(t) for t in tokens
        ):
            parts = tokens
        else:
            return None

    matched_header_tokens = sum(
        1 for p in parts if p.lower() in _TABLE_HEADER_WORDS or _VARIANT_NAMES_RE.match(p)
    )
    if matched_header_tokens < 2 or matched_header_tokens < len(parts):
        return None

    variant_cols = [
        p.title() for p in parts
        if _VARIANT_NAMES_RE.match(p)
        and p.lower() not in {"item", "items", "dish", "dishes", "name", "description", "price", "rate", "amount", "category", "sr", "no", "code", "particulars"}
    ]
    return variant_cols


def _is_table_header_row(row: List[str]) -> bool:
    tokens = {_NON_WORD_CLEAN_RE.sub("", c.lower()) for c in row if c.strip()}
    return len(tokens & _TABLE_HEADER_WORDS) >= 2


def _detect_veg_status(category_name: str, dish_name: str, description: str = "") -> Optional[bool]:
    combined = f"{dish_name} {description}"
    if _NON_VEG_MARKER_RE.search(combined) or _NON_VEG_RE.search(f"{category_name} {combined}"):
        return False
    if _VEG_EVIDENCE_RE.search(f"{category_name} {combined}"):
        return True
    return None


def _clean_dish_name(raw_name: str) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    name = raw_name.strip(" -\u2013\u2014\u00b7.:\t\u25cf\u25cb\u25c9\u25ce\u2022\u25aa\u25ab")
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
    name = _TRAILING_SYM_RE.sub("", name).strip()
    name = _WS_RE.sub(" ", name).strip(" -\u2013\u2014\u00b7.:")
    return name, item_code, spice_level, serving_size


def _format_category_name(raw: str) -> str:
    cleaned = _CAT_TRIM_RE.sub("", raw).strip()
    cleaned = _CONTD_BRACKET_RE.sub("", cleaned).strip()
    cleaned = _CONTD_END_RE.sub("", cleaned).strip(" -:\u2013\u2014")
    if _is_all_caps_text(cleaned):
        return cleaned.title()
    return cleaned


def _compute_confidence(
    source: str,
    ocr_conf: Optional[float],
    name_ok: bool,
    price_conf: float,
    cat_conf: float,
    is_unclassified: bool = False,
) -> Tuple[float, float]:
    base_source = 0.96 if source == "digital" else max(0.45, min(0.92, ocr_conf or 0.75))
    name_conf = round(base_source * (1.0 if name_ok else 0.5), 3)
    if price_conf > 0:
        overall = 0.45 * name_conf + 0.35 * price_conf + 0.20 * cat_conf
    else:
        overall = 0.55 * name_conf + 0.45 * cat_conf * 0.6

    if is_unclassified:
        overall = min(overall, 0.58)
    elif cat_conf < 0.65:
        overall = min(overall, 0.68)

    return name_conf, round(overall, 3)


def _is_line_priced(line: TextLine) -> bool:
    txt = line.text.strip()
    return bool(
        _STANDALONE_PRICE_RE.match(txt)
        or _match_variant_price(txt)
        or _match_line_with_price(txt)
        or _MARKET_PRICE_RE.match(txt)
    )


def _same_col_neighbors(lines: List[TextLine], idx: int) -> Tuple[Optional[TextLine], Optional[TextLine]]:
    line = lines[idx]
    prev_same: Optional[TextLine] = None
    for j in range(idx - 1, -1, -1):
        if lines[j].column_index == line.column_index:
            prev_same = lines[j]
            break
    next_same: Optional[TextLine] = None
    for j in range(idx + 1, len(lines)):
        if line.column_index == -1:
            if lines[j].column_index != -1:
                next_same = lines[j]
                break
        elif lines[j].column_index == line.column_index:
            next_same = lines[j]
            break
    return prev_same, next_same


def _is_centered_in_region(line: TextLine, profile: _PageProfile, page_width: float) -> bool:
    if line.column_index in profile.col_bounds:
        rx0, rx1 = profile.col_bounds[line.column_index]
    else:
        rx0, rx1 = 0.0, page_width
    rwidth = rx1 - rx0
    if rwidth < 80.0 or line.width >= rwidth * 0.78:
        return False
    dish_x0 = profile.col_dish_x0.get(line.column_index, rx0)
    if line.x0 - dish_x0 < 20.0:
        return False
    line_center = (line.x0 + line.x1) / 2.0
    region_center = (rx0 + rx1) / 2.0
    return abs(line_center - region_center) <= max(24.0, rwidth * 0.14)


def _analyze_pages_context(
    page_lines_map: Dict[int, List[TextLine]],
    pages_by_num: Dict[int, PageExtraction],
) -> Dict[int, _PageProfile]:
    """
    Build typography, spacing, alignment, and visual-hierarchy baselines per page
    and across same-source pages in the document without using any keyword dictionary.
    """
    profiles: Dict[int, _PageProfile] = {}
    anchors_by_source: Dict[str, List[float]] = {"digital": [], "ocr": []}
    source_has_hierarchy: Dict[str, bool] = {"digital": False, "ocr": False}

    # First pass: compute per-page dish baselines & detect visual anchors
    page_raw_info: Dict[int, Tuple[str, List[TextLine], List[TextLine], List[float]]] = {}
    for pnum, lines in page_lines_map.items():
        page = pages_by_num[pnum]
        src = "ocr" if page.extraction_method == "ocr" or (lines and all(l.source == "ocr" for l in lines)) else "digital"

        col_bounds: Dict[int, Tuple[float, float]] = {}
        for l in lines:
            if l.column_index == -1:
                continue
            bx0, bx1 = col_bounds.get(l.column_index, (l.x0, l.x1))
            col_bounds[l.column_index] = (min(bx0, l.x0), max(bx1, l.x1))

        dish_lines: List[TextLine] = []
        gaps: List[float] = []
        for idx, l in enumerate(lines):
            txt = l.text.strip()
            prev_same, next_same = _same_col_neighbors(lines, idx)
            if prev_same is not None and l.y0 >= prev_same.y1:
                g = l.y0 - prev_same.y1
                if 0 <= g <= l.height * 2.5:
                    gaps.append(g)

            if _match_variant_price(txt) or _STANDALONE_PRICE_RE.match(txt):
                continue

            if _match_line_with_price(txt) or _MARKET_PRICE_RE.match(txt):
                if not _looks_like_description(txt, l, prev_same):
                    dish_lines.append(l)
            elif (
                not _STANDALONE_PRICE_RE.match(txt)
                and not _match_variant_price(txt)
                and not _looks_like_description(txt, l, prev_same)
                and next_same is not None
            ):
                nxt = next_same.text.strip()
                if (
                    _STANDALONE_PRICE_RE.match(nxt)
                    or _match_variant_price(nxt)
                    or _looks_like_description(nxt, next_same, l)
                ):
                    dish_lines.append(l)

        ref_lines = dish_lines if dish_lines else [l for l in lines if not _looks_like_description(l.text, l)]
        if not ref_lines:
            ref_lines = lines

        body_font_size = float(median([l.font_size for l in ref_lines])) if ref_lines else 11.0
        dish_bold_ratio = (sum(1 for l in ref_lines if l.is_bold) / len(ref_lines)) if ref_lines else 0.0
        dish_caps_ratio = (
            sum(1 for l in ref_lines if _is_all_caps_text(_clean_dish_name(l.text)[0])) / len(ref_lines)
            if ref_lines
            else 0.0
        )

        colors = Counter(l.text_color for l in ref_lines)
        dom_color, dom_color_cnt = colors.most_common(1)[0] if colors else (0, 0)
        color_cons = dom_color_cnt / max(1, len(ref_lines))

        fonts = Counter(_base_font_name(l.font_name) for l in ref_lines if _base_font_name(l.font_name))
        dom_font, dom_font_cnt = fonts.most_common(1)[0] if fonts else ("", 0)
        font_cons = dom_font_cnt / max(1, len(ref_lines))

        med_gap = float(median(gaps)) if gaps else body_font_size * 0.45

        col_dish_x0: Dict[int, float] = {}
        for cidx in col_bounds:
            cx0s = [l.x0 for l in ref_lines if l.column_index == cidx]
            if cx0s:
                col_dish_x0[cidx] = float(median(cx0s))

        prof = _PageProfile(
            body_font_size=body_font_size,
            dish_bold_ratio=dish_bold_ratio,
            dish_caps_ratio=dish_caps_ratio,
            dominant_dish_color=dom_color,
            dish_color_consistency=color_cons,
            dominant_dish_font=dom_font,
            dish_font_consistency=font_cons,
            median_item_gap=med_gap,
            col_bounds=col_bounds,
            col_dish_x0=col_dish_x0,
        )
        profiles[pnum] = prof
        page_raw_info[pnum] = (src, lines, ref_lines, gaps)

        # Detect strong visual heading anchors on this page
        for idx, l in enumerate(lines):
            txt = l.text.strip()
            if _is_line_priced(l) or _extract_borderless_variant_headers(txt) is not None:
                continue
            prev_same, next_same = _same_col_neighbors(lines, idx)
            if _looks_like_description(txt, l, prev_same) or next_same is None:
                continue
            nxt = next_same.text.strip()
            if (
                _STANDALONE_PRICE_RE.match(nxt)
                or _match_variant_price(nxt)
                or _looks_like_description(nxt, next_same, l)
            ):
                continue

            words = _extract_alpha_words(txt)
            if not (1 <= len(words) <= 6):
                continue

            gap_before = (l.y0 - prev_same.y1) if (prev_same and l.y0 >= prev_same.y1) else 0.0
            size_thresh = 1.24 if src == "ocr" else 1.13
            is_larger = body_font_size > 0 and l.font_size >= body_font_size * size_thresh
            is_bold_contrast = l.is_bold and dish_bold_ratio < 0.35
            is_color_contrast = l.source == "digital" and color_cons >= 0.60 and l.text_color != dom_color
            is_centered = _is_centered_in_region(l, prof, page.width)
            is_banner = l.column_index == -1
            is_gapped = prev_same is not None and gap_before >= max(l.height * 0.78, med_gap * 1.55)
            is_caps_contrast = _is_all_caps_text(txt) and dish_caps_ratio < 0.25 and len(words) <= 4
            is_decorated = l.has_decoration
            is_marked = bool(_EXPLICIT_HEADING_MARKER_RE.match(txt))

            if is_larger:
                anchors_by_source[src].append(l.font_size)
                prof.has_visual_hierarchy = True
                source_has_hierarchy[src] = True
            elif sum([is_bold_contrast, is_color_contrast, is_centered, is_banner, is_gapped, is_caps_contrast, is_decorated, is_marked]) >= 2:
                prof.has_visual_hierarchy = True
                source_has_hierarchy[src] = True
            elif is_bold_contrast or is_decorated or is_banner or is_marked:
                prof.has_visual_hierarchy = True
                source_has_hierarchy[src] = True

    # Propagate same-source document hierarchy & larger-font tier
    for pnum, prof in profiles.items():
        src = page_raw_info[pnum][0]
        prof.doc_has_visual_hierarchy = source_has_hierarchy.get(src, False)
        larger_sizes = anchors_by_source.get(src, [])
        if larger_sizes and prof.body_font_size > 0:
            min_anchor = min(larger_sizes)
            if min_anchor >= prof.body_font_size * 1.12:
                prof.has_larger_heading_tier = True
                prof.larger_heading_min_size = min_anchor * 0.94

    return profiles


def _analyze_following_block(
    lines: List[TextLine],
    idx: int,
    profile: _PageProfile,
) -> Tuple[int, bool, float]:
    """
    Inspect subsequent lines in the same column/band to see whether they resemble
    priced menu items (inline or multi-line Title->Desc/Price/Variants).
    Returns (following_priced_items, first_following_is_item, avg_item_width).
    """
    line = lines[idx]
    priced_items = 0
    first_is_item = False
    widths: List[float] = []

    j = idx + 1
    checked_blocks = 0
    while j < len(lines) and checked_blocks < 6:
        cand = lines[j]
        if line.column_index == -1:
            if cand.column_index == -1:
                break
        elif cand.column_index != line.column_index:
            break

        ctxt = cand.text.strip()
        # Stop if we hit a clear visual heading below
        if (
            not _is_line_priced(cand)
            and profile.body_font_size > 0
            and cand.font_size >= profile.body_font_size * (1.24 if cand.source == "ocr" else 1.14)
        ):
            break

        if _match_line_with_price(ctxt) or _MARKET_PRICE_RE.match(ctxt):
            priced_items += 1
            if checked_blocks == 0:
                first_is_item = True
            widths.append(cand.width)
            checked_blocks += 1
            j += 1
            continue

        # Multi-line dish block: Title -> (Description)* -> (Standalone Price | Variant Price)
        if not _looks_like_description(ctxt, cand):
            k = j + 1
            found_block_price = False
            while k < len(lines) and k <= j + 4:
                nxt = lines[k]
                if line.column_index != -1 and nxt.column_index != line.column_index:
                    break
                ntxt = nxt.text.strip()
                if _STANDALONE_PRICE_RE.match(ntxt) or _match_variant_price(ntxt):
                    found_block_price = True
                    break
                if _looks_like_description(ntxt, nxt, lines[k - 1]):
                    k += 1
                    continue
                break
            if found_block_price:
                priced_items += 1
                if checked_blocks == 0:
                    first_is_item = True
                widths.append(cand.width)
                checked_blocks += 1
                j = k + 1
                continue

        # Stop counting consecutive block if we hit another unpriced non-item line
        if checked_blocks == 0 and _looks_like_description(ctxt, cand, line):
            return 0, False, 0.0
        checked_blocks += 1
        j += 1

    avg_w = (sum(widths) / len(widths)) if widths else 0.0
    return priced_items, first_is_item, avg_w


def _score_category_heading(
    line: TextLine,
    lines: List[TextLine],
    idx: int,
    profile: _PageProfile,
    page_width: float,
    current_category: str,
    current_cat_has_items: bool,
    current_cat_font_size: Optional[float],
) -> float:
    """Score an unpriced candidate line using independent typographic, layout, and contextual signals."""
    text = line.text.strip()
    if not (2 <= len(text) <= 60):
        return 0.0
    if _NOISE_LINE_RE.match(text) or _STANDALONE_PRICE_RE.match(text) or _MARKET_PRICE_RE.match(text):
        return 0.0
    if _extract_borderless_variant_headers(text) is not None:
        return 0.0
    if text.endswith((".", "?", "!")):
        return 0.0

    prev_same, next_same = _same_col_neighbors(lines, idx)
    if next_same is None:
        return 0.0
    if _looks_like_description(text, line, prev_same):
        return 0.0

    words = _extract_alpha_words(text)
    if not (1 <= len(words) <= 6):
        return 0.0

    # Dish-specific markers disqualify heading role
    if _ITEM_CODE_RE.match(text) or _PORTION_PARENS_RE.search(text):
        return 0.05
    if re.search(r"[\u25cf\u25cb\u25c9\u25ce\u2022\u25aa\u25ab]", text) or _VEG_MARKER_RE.search(text) or _NON_VEG_MARKER_RE.search(text):
        return 0.05

    nxt = next_same.text.strip()
    if _looks_like_description(nxt, next_same, line) or _STANDALONE_PRICE_RE.match(nxt) or _match_variant_price(nxt):
        return 0.05

    following_priced_items, first_following_is_item, avg_item_width = _analyze_following_block(lines, idx, profile)

    score = 0.0

    # 1. Font size relative to body/dish baseline
    if profile.body_font_size > 0:
        ratio = line.font_size / profile.body_font_size
        if line.source == "digital":
            if ratio >= 1.28:
                score += 0.36
            elif ratio >= 1.13:
                score += 0.30
            elif ratio >= 1.05 and line.is_bold and profile.dish_bold_ratio < 0.35:
                score += 0.16
            if profile.has_larger_heading_tier and line.font_size < profile.larger_heading_min_size:
                score -= 0.25
        else:
            if ratio >= 1.35:
                score += 0.34
            elif ratio >= 1.22:
                score += 0.28
            if profile.has_larger_heading_tier and line.font_size < profile.larger_heading_min_size:
                score -= 0.20

    # 2. Bold formatting, font family, color, and visual decoration
    if line.is_bold and profile.dish_bold_ratio < 0.35:
        score += 0.24
    if line.source == "digital":
        if profile.dish_color_consistency >= 0.60 and line.text_color != profile.dominant_dish_color:
            score += 0.16
        cand_font = _base_font_name(line.font_name)
        if profile.dish_font_consistency >= 0.60 and cand_font and profile.dominant_dish_font and cand_font != profile.dominant_dish_font:
            score += 0.12
    if line.has_decoration:
        score += 0.22

    # 3. Vertical spacing (only measured within the same column)
    if prev_same is not None and line.y0 >= prev_same.y1:
        gap_before = line.y0 - prev_same.y1
        if gap_before >= max(line.height * 0.78, profile.median_item_gap * 1.50):
            score += 0.18
        elif profile.median_item_gap > 0 and gap_before >= profile.median_item_gap * 1.25:
            score += 0.08
        elif profile.median_item_gap > 4.0 and gap_before < profile.median_item_gap * 0.65:
            score -= 0.08

    # 4. Horizontal alignment and position
    if line.column_index == -1:
        score += 0.24
    elif _is_centered_in_region(line, profile, page_width):
        score += 0.22
    else:
        dish_x0 = profile.col_dish_x0.get(line.column_index)
        if dish_x0 is not None and line.x0 > dish_x0 + 12.0:
            score -= 0.18

    if prev_same is None:
        if current_category == UNCLASSIFIED_CATEGORY:
            score += 0.14
        elif line.page_number == 1:
            score += 0.10
        elif line.source == "ocr":
            # OCR pages lack PDF bold/font metadata; top-of-page position carries modest weight
            score += 0.10
        else:
            # Continuing onto page 2+: avoid breaking an active category without visual evidence
            score += 0.02

    # 5. Formatting, explicit heading markers, and case contrast
    if _EXPLICIT_HEADING_MARKER_RE.match(text):
        score += 0.26
    caps_contrast = _is_all_caps_text(text) and profile.dish_caps_ratio < 0.25 and len(words) <= 4
    if caps_contrast:
        score += 0.22 if line.source == "ocr" else 0.20

    if len(words) <= 4 and avg_item_width > 0 and line.width < avg_item_width * 0.85:
        score += 0.04
    if len(words) >= 5 and not (line.is_bold or line.column_index == -1 or (profile.body_font_size > 0 and line.font_size >= profile.body_font_size * 1.13)):
        score -= 0.12

    # 6. Contextual lookahead: subsequent lines resemble priced menu items
    if following_priced_items >= 2:
        score += 0.22
    elif following_priced_items == 1:
        score += 0.12
    else:
        score -= 0.20

    if not first_following_is_item and score < 0.35:
        score -= 0.12

    # OCR top-of-page ALL-CAPS heading contrast above 2+ mixed-case priced items
    if (
        line.source == "ocr"
        and prev_same is None
        and caps_contrast
        and following_priced_items >= 2
        and first_following_is_item
    ):
        score += 0.08

    # 7. Empty-category guard: don't replace a just-opened empty category unless strictly more prominent
    if current_category != UNCLASSIFIED_CATEGORY and not current_cat_has_items:
        strictly_stronger = (
            line.column_index == -1
            or (current_cat_font_size is not None and line.font_size > current_cat_font_size * 1.08)
        )
        if not strictly_stronger:
            score -= 0.35

    # 8. Uniform-layout fallback ONLY when the entire document has zero visual heading hierarchy
    if (
        not profile.doc_has_visual_hierarchy
        and not any(ch.isdigit() for ch in text)
        and first_following_is_item
    ):
        if prev_same is None and current_category == UNCLASSIFIED_CATEGORY and 1 <= len(words) <= 4 and following_priced_items >= 2:
            score += 0.16
        elif 1 <= len(words) <= 3 and _ends_with_english_plural(words[-1]):
            score += 0.40

    # Reduce confidence if OCR recognition confidence on the heading line itself is very low
    if line.source == "ocr" and line.ocr_confidence is not None and line.ocr_confidence < 0.60:
        score *= 0.80

    return max(0.0, min(0.98, round(score, 3)))


def _create_extracted_item(
    name: str,
    category_name: str,
    category_conf: float,
    page_number: int,
    source: str,
    ocr_confidence: Optional[float],
    description: Optional[str] = None,
    price_rupees: Optional[float] = None,
    price_paise: Optional[int] = None,
    price_conf: float = 0.0,
    variants: Optional[List[ExtractedVariant]] = None,
    extra_flags: Optional[List[str]] = None,
) -> ExtractedItem:
    clean_name, item_code, spice, serving = _clean_dish_name(name)
    is_unclassified = category_name == UNCLASSIFIED_CATEGORY
    flags: List[str] = []
    if price_paise is None:
        flags.append("missing_price")
    if is_unclassified:
        flags.append("unclassified_category")
    elif category_conf < 0.65:
        flags.append("uncertain_category")
    if source == "ocr" and ocr_confidence is not None and ocr_confidence < 0.65:
        flags.append("low_ocr_confidence")
    if extra_flags:
        for f in extra_flags:
            if f not in flags:
                flags.append(f)

    name_conf, overall = _compute_confidence(
        source=source,
        ocr_conf=ocr_confidence,
        name_ok=True,
        price_conf=price_conf,
        cat_conf=category_conf,
        is_unclassified=is_unclassified,
    )
    return ExtractedItem(
        name=clean_name,
        description=description,
        price_rupees=price_rupees,
        price_paise=price_paise,
        category_name=category_name,
        is_unclassified=is_unclassified,
        is_veg=_detect_veg_status(category_name, clean_name, description or ""),
        spice_level=spice,
        serving_size=serving,
        item_code=item_code,
        variants=list(variants or []),
        source_page=page_number,
        confidence=overall,
        name_confidence=name_conf,
        price_confidence=price_conf,
        category_confidence=category_conf,
        validation_flags=flags,
    )


def _parse_table_row_item(
    name_cell: str,
    value_cells: List[str],
    variant_headers: List[str],
    cat: str,
    cat_conf: float,
    page_number: int,
    item_code_prefix: Optional[str] = None,
) -> ExtractedItem:
    desc_cell: Optional[str] = None
    variants: List[ExtractedVariant] = []
    price_rupees: Optional[float] = None
    price_paise: Optional[int] = None

    for col_offset, cell in enumerate(value_cells):
        if not cell:
            continue
        pm = _STANDALONE_PRICE_RE.match(cell)
        if pm:
            r, p = _to_rupees_and_paise(pm.group("price"))
            if r is not None and p is not None:
                if variant_headers and col_offset < len(variant_headers):
                    vname = variant_headers[col_offset]
                    if vname.lower() not in ("price", "rate", "amount"):
                        variants.append(ExtractedVariant(vname, r, p))
                if price_paise is None:
                    price_rupees, price_paise = r, p
            continue

        # Multi-price cell inside a table (e.g. "160 / 280" or "Half 160 / Full 280")
        cell_inline_vars: List[ExtractedVariant] = []
        for vm in _INLINE_VARIANT_PAIR_RE.finditer(cell):
            vr, vp = _to_rupees_and_paise(vm.group("price"))
            if vr is not None and vp is not None:
                cell_inline_vars.append(ExtractedVariant(vm.group("vname").strip().title(), vr, vp))
        if cell_inline_vars:
            variants.extend(cell_inline_vars)
            if price_paise is None:
                price_rupees, price_paise = cell_inline_vars[0].price_rupees, cell_inline_vars[0].price_paise
            continue

        cell_nums = [
            _to_rupees_and_paise(m.group("num"))
            for m in _PRICE_TOKEN_RE.finditer(cell)
        ]
        valid_cell_nums = [(r, p) for r, p in cell_nums if r is not None and p is not None]
        if valid_cell_nums and not _has_dish_text(re.sub(r"\d+", "", cell)):
            if len(valid_cell_nums) == 2:
                variants.extend([
                    ExtractedVariant("Half", valid_cell_nums[0][0], valid_cell_nums[0][1]),
                    ExtractedVariant("Full", valid_cell_nums[1][0], valid_cell_nums[1][1]),
                ])
            if price_paise is None:
                price_rupees, price_paise = valid_cell_nums[0]
            continue

        if _looks_like_description(cell) or (len(cell) > 12 and not _PRICE_TOKEN_RE.search(cell)):
            desc_cell = f"{desc_cell} {cell}".strip() if desc_cell else cell

    if variants and price_paise is None:
        price_rupees = variants[0].price_rupees
        price_paise = variants[0].price_paise

    price_conf = 0.96 if price_paise is not None else 0.0
    item = _create_extracted_item(
        name=name_cell,
        category_name=cat,
        category_conf=cat_conf,
        page_number=page_number,
        source="digital",
        ocr_confidence=None,
        description=desc_cell,
        price_rupees=price_rupees,
        price_paise=price_paise,
        price_conf=price_conf,
        variants=variants,
    )
    if item_code_prefix and not item.item_code:
        item.item_code = item_code_prefix
    return item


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
    has_leading_serial_col = False
    for row_idx, row in enumerate(table.rows):
        non_empty = [c for c in row if c.strip()]
        if not non_empty:
            continue
        if _is_table_header_row(row):
            first_tok = re.sub(r"[^\w]", "", row[0].lower()) if row else ""
            has_leading_serial_col = first_tok in {"sr", "no", "srno", "sno", "sl", "code"}
            name_start = 2 if (has_leading_serial_col and len(row) >= 3) else 1
            if len(row) > name_start + 1:
                variant_headers = [c.strip() for c in row[name_start:]]
            else:
                variant_headers = []
            continue
        if len(non_empty) == 1 and not _PRICE_TOKEN_RE.search(non_empty[0]):
            if items and _looks_like_description(non_empty[0]):
                prev_desc = items[-1].description
                items[-1].description = f"{prev_desc} {non_empty[0]}".strip() if prev_desc else non_empty[0]
            else:
                cat = _format_category_name(non_empty[0])
                cat_conf = 0.88
            continue

        # Handle paired 4-column side-by-side layout: [Dish1, Price1, Dish2, Price2]
        if (
            len(row) == 4
            and _has_dish_text(row[0].strip())
            and _STANDALONE_PRICE_RE.match(row[1].strip())
            and _has_dish_text(row[2].strip())
            and not _STANDALONE_PRICE_RE.match(row[2].strip())
            and not _looks_like_description(row[2].strip())
            and _STANDALONE_PRICE_RE.match(row[3].strip())
        ):
            items.append(
                _parse_table_row_item(row[0].strip(), [row[1].strip()], [], cat, cat_conf, page_number)
            )
            items.append(
                _parse_table_row_item(row[2].strip(), [row[3].strip()], [], cat, cat_conf, page_number)
            )
            continue

        # Support leading Sr. No. / Item Code column
        col0 = row[0].strip()
        if (
            len(row) >= 3
            and (has_leading_serial_col or re.fullmatch(r"\d{1,4}\.?", col0))
            and not _has_dish_text(col0)
            and _has_dish_text(row[1].strip())
        ):
            name_cell = row[1].strip()
            value_cells = row[2:]
            code_prefix = col0.rstrip(".") if re.fullmatch(r"[A-Za-z0-9-]{2,12}", col0.rstrip(".")) else None
        else:
            name_cell = col0
            value_cells = row[1:]
            code_prefix = None

        if not _has_dish_text(name_cell):
            continue

        items.append(
            _parse_table_row_item(
                name_cell,
                value_cells,
                variant_headers,
                cat,
                cat_conf,
                page_number,
                item_code_prefix=code_prefix,
            )
        )
    return items, cat, cat_conf


def parse_ordered_pages(pages: List[PageExtraction]) -> List[ExtractedCategory]:
    """Parse layout-ordered pages into categories, dishes, descriptions, prices, and variants."""
    categories_map: Dict[str, ExtractedCategory] = {}
    current_category = UNCLASSIFIED_CATEGORY
    current_cat_conf = 0.35
    current_cat_font_size: Optional[float] = None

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

    # Filter non-table, non-noise lines per page so profile analysis and parsing share exact line indices
    page_lines_map: Dict[int, List[TextLine]] = {}
    pages_by_num: Dict[int, PageExtraction] = {}
    for page in pages:
        if page.extraction_status == "failed":
            continue
        pages_by_num[page.page_number] = page
        table_bboxes = [(t.x0, t.y0, t.x1, t.y1) for t in page.tables]

        def inside_table(line: TextLine) -> bool:
            for bx0, by0, bx1, by1 in table_bboxes:
                if line.x0 >= bx0 - 10 and line.x1 <= bx1 + 10 and line.y_center >= by0 - 10 and line.y_center <= by1 + 10:
                    return True
            return False

        filtered: List[TextLine] = []
        for l in page.lines:
            if inside_table(l):
                continue
            t = l.text.strip()
            if len(t) < 2 or _NOISE_LINE_RE.match(t) or re.fullmatch(r"[-\u2013\u2014=_*.\s]+", t):
                continue
            filtered.append(l)
        page_lines_map[page.page_number] = filtered

    profiles = _analyze_pages_context(page_lines_map, pages_by_num)

    for page in pages:
        if page.extraction_status == "failed":
            continue

        # 1. Process detected tables first
        for tbl in page.tables:
            tbl_items, current_category, current_cat_conf = _parse_table_region(
                tbl, current_category, current_cat_conf, page.page_number
            )
            for item in tbl_items:
                cat_obj = get_or_create_category(item.category_name, item.category_confidence, page.page_number)
                cat_obj.items.append(item)

        lines = page_lines_map.get(page.page_number, [])
        if not lines:
            continue

        profile = profiles[page.page_number]
        # (name, line, desc, extra_flags)
        pending_dish: Optional[Tuple[str, TextLine, Optional[str], List[str]]] = None
        last_item: Optional[ExtractedItem] = None
        last_item_line: Optional[TextLine] = None
        prev_col: Optional[int] = None
        active_variant_headers: List[str] = []

        def flush_pending_missing() -> None:
            nonlocal pending_dish, last_item, last_item_line
            if pending_dish is None:
                return
            p_name, p_line, p_desc, p_flags = pending_dish
            if _has_dish_text(p_name):
                item = _create_extracted_item(
                    name=p_name,
                    category_name=current_category,
                    category_conf=current_cat_conf,
                    page_number=page.page_number,
                    source=p_line.source,
                    ocr_confidence=p_line.ocr_confidence,
                    description=p_desc,
                    price_rupees=None,
                    price_paise=None,
                    price_conf=0.0,
                    extra_flags=p_flags,
                )
                get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(item)
                last_item = item
                last_item_line = p_line
            pending_dish = None

        for idx, line in enumerate(lines):
            text = line.text.strip()

            # Flush and isolate item attachments across column boundaries
            if prev_col is not None and line.column_index != prev_col:
                flush_pending_missing()
                last_item = None
                last_item_line = None
                if line.column_index != -1:
                    active_variant_headers = []
            prev_col = line.column_index

            prev_same, _ = _same_col_neighbors(lines, idx)

            # A. Variant price line belonging to pending_dish or last_item
            var_match = _match_variant_price(text)
            if var_match:
                vname = var_match.group("vname").strip().title()
                vr, vp = _to_rupees_and_paise(var_match.group("price"))
                if vr is not None and vp is not None:
                    if pending_dish is not None:
                        p_name, p_line, p_desc, p_flags = pending_dish
                        new_item = _create_extracted_item(
                            name=p_name,
                            category_name=current_category,
                            category_conf=current_cat_conf,
                            page_number=page.page_number,
                            source=p_line.source,
                            ocr_confidence=p_line.ocr_confidence,
                            description=p_desc,
                            price_rupees=vr,
                            price_paise=vp,
                            price_conf=0.90,
                            variants=[ExtractedVariant(vname, vr, vp)],
                            extra_flags=p_flags,
                        )
                        get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                        last_item = new_item
                        last_item_line = line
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

            # B. Standalone price on its own line (for pending_dish, including multi-price "175/195")
            standalone = _STANDALONE_PRICE_RE.match(text)
            if standalone and pending_dish is not None:
                nums = [_to_rupees_and_paise(m.group("num")) for m in _PRICE_TOKEN_RE.finditer(text)]
                valid_nums = [(r, p) for r, p in nums if r is not None and p is not None]
                p_name, p_line, p_desc, p_flags = pending_dish
                if valid_nums and _has_dish_text(p_name):
                    st_vars: List[ExtractedVariant] = []
                    pr, pp = valid_nums[0]
                    if len(valid_nums) >= 2:
                        labels = (
                            active_variant_headers
                            if active_variant_headers and len(active_variant_headers) == len(valid_nums)
                            else _infer_inline_variant_labels(p_name, len(valid_nums))
                        )
                        if labels:
                            st_vars = [ExtractedVariant(lbl, r, p) for lbl, (r, p) in zip(labels, valid_nums)]
                        elif len(valid_nums) == 2:
                            st_vars = [
                                ExtractedVariant("Half", valid_nums[0][0], valid_nums[0][1]),
                                ExtractedVariant("Full", valid_nums[1][0], valid_nums[1][1]),
                            ]
                        elif len(valid_nums) == 3:
                            st_vars = [
                                ExtractedVariant("Small", valid_nums[0][0], valid_nums[0][1]),
                                ExtractedVariant("Medium", valid_nums[1][0], valid_nums[1][1]),
                                ExtractedVariant("Large", valid_nums[2][0], valid_nums[2][1]),
                            ]
                        else:
                            st_vars = [
                                ExtractedVariant(f"Option {vi + 1}", r, p)
                                for vi, (r, p) in enumerate(valid_nums)
                            ]
                    new_item = _create_extracted_item(
                        name=p_name,
                        category_name=current_category,
                        category_conf=current_cat_conf,
                        page_number=page.page_number,
                        source=p_line.source,
                        ocr_confidence=p_line.ocr_confidence,
                        description=p_desc,
                        price_rupees=pr,
                        price_paise=pp,
                        price_conf=0.90,
                        variants=st_vars,
                        extra_flags=p_flags,
                    )
                    get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                    last_item = new_item
                    last_item_line = p_line
                pending_dish = None
                continue

            # B2. Explicit "Market Price" / "Seasonal" item
            mp_match = _MARKET_PRICE_RE.match(text)
            if mp_match and _has_dish_text(mp_match.group("name")):
                flush_pending_missing()
                new_item = _create_extracted_item(
                    name=mp_match.group("name"),
                    category_name=current_category,
                    category_conf=current_cat_conf,
                    page_number=page.page_number,
                    source=line.source,
                    ocr_confidence=line.ocr_confidence,
                    price_conf=0.0,
                )
                get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                last_item = new_item
                last_item_line = line
                continue

            # B3. Inline modifier surcharge note (e.g. "Milk Shake with Ice Cream Rs. 50 Extra")
            surcharge_note_m = _SURCHARGE_NOTE_RE.match(text)
            if surcharge_note_m and last_item is not None and pending_dish is None:
                note_words = {w.lower() for w in _extract_alpha_words(surcharge_note_m.group("name")) if len(w) >= 3}
                last_words = {w.lower() for w in _extract_alpha_words(last_item.name) if len(w) >= 3}
                col_bounds = profile.col_bounds.get(line.column_index)
                narrower_than_col = bool(col_bounds and line.x1 < col_bounds[1] - 80.0)
                if note_words & last_words or narrower_than_col or re.match(r"^(?:with|add|make\s+it)\b", text, re.IGNORECASE):
                    last_item.description = f"{last_item.description} ({text})".strip() if last_item.description else text
                    last_item_line = line
                    continue

            # C. Line containing dish name + price (including inline variants and multi-price columns)
            price_line = _match_line_with_price(text)
            if price_line:
                raw_name, price_block, _ = price_line

                inline_vars: List[ExtractedVariant] = []
                first_var_match = None
                for vm in _INLINE_VARIANT_PAIR_RE.finditer(text):
                    if first_var_match is None:
                        first_var_match = vm
                    vr, vp = _to_rupees_and_paise(vm.group("price"))
                    if vr is not None and vp is not None:
                        inline_vars.append(ExtractedVariant(vm.group("vname").strip().title(), vr, vp))

                nums = [_to_rupees_and_paise(m.group("num")) for m in _PRICE_TOKEN_RE.finditer(price_block)]
                valid_nums = [(r, p) for r, p in nums if r is not None and p is not None]

                if valid_nums:
                    desc_text: Optional[str] = None
                    p_flags: List[str] = []
                    consumed_pending = False
                    if _looks_like_description(raw_name, line, prev_same) and pending_dish is not None:
                        desc_text = raw_name
                        raw_name = pending_dish[0]
                        p_flags = pending_dish[3]
                        consumed_pending = True
                    elif (
                        pending_dish is not None
                        and pending_dish[0].rstrip().endswith(("/", "-", "&", ","))
                        and (line.y0 - pending_dish[1].y0) <= 22.0
                        and not _is_all_caps_text(pending_dish[0])
                    ):
                        # Rejoin wrapped multi-line dish names (e.g. "Raita - Boondi/" + "Pineapple / Vegetable / Potato   180")
                        sep = "" if pending_dish[0].rstrip().endswith("/") else " "
                        raw_name = f"{pending_dish[0].rstrip()}{sep}{raw_name}"
                        desc_text = pending_dish[2]
                        p_flags = pending_dish[3]
                        consumed_pending = True
                    elif pending_dish is not None and not _has_dish_text(raw_name):
                        raw_name = pending_dish[0]
                        p_flags = pending_dish[3]
                        consumed_pending = True

                    if consumed_pending:
                        pending_dish = None
                    else:
                        flush_pending_missing()
                    if _has_dish_text(raw_name):
                        if inline_vars and first_var_match is not None:
                            prefix = text[: first_var_match.start()].strip(" ()-/|:,")
                            if _has_dish_text(prefix):
                                raw_name = prefix
                            else:
                                raw_name = _INLINE_VARIANT_PAIR_RE.sub("", raw_name).strip(" ()-/|:,")
                        pr, pp = valid_nums[0]
                        if inline_vars:
                            pr = inline_vars[0].price_rupees
                            pp = inline_vars[0].price_paise
                        elif len(valid_nums) >= 2:
                            if active_variant_headers and len(active_variant_headers) == len(valid_nums):
                                inline_vars = [
                                    ExtractedVariant(vh, num_r, num_p)
                                    for vh, (num_r, num_p) in zip(active_variant_headers, valid_nums)
                                ]
                            else:
                                paren_labels = _infer_inline_variant_labels(raw_name, len(valid_nums))
                                if paren_labels:
                                    inline_vars = [
                                        ExtractedVariant(lbl, num_r, num_p)
                                        for lbl, (num_r, num_p) in zip(paren_labels, valid_nums)
                                    ]
                                elif len(valid_nums) == 2:
                                    inline_vars = [
                                        ExtractedVariant("Half", valid_nums[0][0], valid_nums[0][1]),
                                        ExtractedVariant("Full", valid_nums[1][0], valid_nums[1][1]),
                                    ]
                                elif len(valid_nums) == 3:
                                    inline_vars = [
                                        ExtractedVariant("Small", valid_nums[0][0], valid_nums[0][1]),
                                        ExtractedVariant("Medium", valid_nums[1][0], valid_nums[1][1]),
                                        ExtractedVariant("Large", valid_nums[2][0], valid_nums[2][1]),
                                    ]
                                else:
                                    inline_vars = [
                                        ExtractedVariant(f"Option {vi + 1}", num_r, num_p)
                                        for vi, (num_r, num_p) in enumerate(valid_nums)
                                    ]

                        new_item = _create_extracted_item(
                            name=raw_name,
                            category_name=current_category,
                            category_conf=current_cat_conf,
                            page_number=page.page_number,
                            source=line.source,
                            ocr_confidence=line.ocr_confidence,
                            description=desc_text,
                            price_rupees=pr,
                            price_paise=pp,
                            price_conf=0.95,
                            variants=inline_vars,
                            extra_flags=p_flags,
                        )
                        get_or_create_category(current_category, current_cat_conf, page.page_number).items.append(new_item)
                        last_item = new_item
                        last_item_line = line
                        continue

            # C2. Borderless table column header row (e.g. "Half   Full", "Item   Small   Medium   Large")
            hdr_cols = _extract_borderless_variant_headers(text)
            if hdr_cols is not None:
                flush_pending_missing()
                active_variant_headers = hdr_cols
                continue

            # D. Description line (attach to pending_dish or last_item; never treat as dish/category)
            if _looks_like_description(text, line, prev_same):
                if pending_dish is not None:
                    p_name, p_line, p_desc, p_flags = pending_dish
                    combined_desc = f"{p_desc} {text}".strip() if p_desc else text
                    pending_dish = (p_name, p_line, combined_desc, p_flags)
                elif last_item is not None:
                    last_item.description = f"{last_item.description} {text}".strip() if last_item.description else text
                continue

            # E. Unpriced line: context-aware distinction between Category Heading, Uncertain Candidate, and Dish
            cur_cat_obj = categories_map.get(current_category.strip().casefold())
            cur_cat_has_items = bool(cur_cat_obj and cur_cat_obj.items)

            heading_score = _score_category_heading(
                line=line,
                lines=lines,
                idx=idx,
                profile=profile,
                page_width=page.width,
                current_category=current_category,
                current_cat_has_items=cur_cat_has_items,
                current_cat_font_size=current_cat_font_size,
            )

            if heading_score >= CONFIDENT_HEADING_THRESHOLD:
                flush_pending_missing()
                current_category = _format_category_name(text)
                current_cat_conf = heading_score
                current_cat_font_size = line.font_size
                active_variant_headers = []
                get_or_create_category(current_category, current_cat_conf, page.page_number)
                last_item = None
                last_item_line = None
                continue

            if (
                pending_dish is None
                and last_item is not None
                and last_item_line is not None
                and last_item.name.rstrip().endswith("/")
                and (line.y0 - last_item_line.y0) <= 22.0
                and len(_extract_alpha_words(text)) <= 4
                and not _is_all_caps_text(text)
            ):
                cont, _, _, _ = _clean_dish_name(text)
                if cont:
                    last_item.name = f"{last_item.name.rstrip()}{cont}"
                    last_item_line = line
                    continue

            extra_flags: List[str] = []
            if UNCERTAIN_HEADING_THRESHOLD <= heading_score < CONFIDENT_HEADING_THRESHOLD:
                # Uncertain heading: do not force-create a category; route to Unclassified Items for Admin review
                flush_pending_missing()
                current_category = UNCLASSIFIED_CATEGORY
                current_cat_conf = round(max(0.25, heading_score * 0.7), 3)
                current_cat_font_size = None
                active_variant_headers = []
                last_item = None
                last_item_line = None
                extra_flags.append("uncertain_category")

            # Treat as a pending dish (may be followed by description, price, or variants)
            flush_pending_missing()
            pending_dish = (text, line, None, extra_flags)

        # Flush trailing pending_dish at end of page
        flush_pending_missing()

    return [c for c in categories_map.values() if c.items]
