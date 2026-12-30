import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# Dynamically discover all Unicode currency symbols (category 'Sc') at import time
_CURRENCY_CHARS = "".join(
    chr(cp) for cp in range(0x110000) if unicodedata.category(chr(cp)) == "Sc"
)
_UNIT_EXCLUSION = r"(?!(?:ML|GM|KG|PC|PCS|OZ|LB|CM|MM|XL|NO|ID|SL|SR)\b)"
CURRENCY_PREFIX_RE_STR = (
    rf"(?:[{re.escape(_CURRENCY_CHARS)}]|(?i:Rs\.?)|{_UNIT_EXCLUSION}(?-i:[A-Z]{{2,3}})(?=\s*\d))"
)
CURRENCY_SUFFIX_RE_STR = (
    rf"(?:[{re.escape(_CURRENCY_CHARS)}]|(?i:Rs\.?)|(?<=\d)\s*{_UNIT_EXCLUSION}(?-i:[A-Z]{{2,3}}))"
)
NUMBER_TOKEN_RE_STR = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)"
PRICE_TERMINATOR_RE_STR = r"(?:/-|\.-)?"
_SINGLE_PRICE_ATOM_RE_STR = (
    rf"(?:(?:{CURRENCY_PREFIX_RE_STR}\s*)?{NUMBER_TOKEN_RE_STR}(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR})"
)

SINGLE_PRICE_ONLY_RE = re.compile(
    rf"^(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<price>{NUMBER_TOKEN_RE_STR})(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}$",
    re.IGNORECASE,
)
PRICE_ONLY_RE = re.compile(
    rf"^(?P<price>{_SINGLE_PRICE_ATOM_RE_STR}(?:\s*(?:/|\||•)\s*{_SINGLE_PRICE_ATOM_RE_STR})*)$",
    re.IGNORECASE,
)
ENDS_WITH_PRICE_RE = re.compile(
    rf"(?:\s|[-:\u2013\u2014.\u00b7])(?:{_SINGLE_PRICE_ATOM_RE_STR}(?:\s*(?:/|\||•)\s*{_SINGLE_PRICE_ATOM_RE_STR})*)$",
    re.IGNORECASE,
)


@dataclass
class TextLine:
    text: str
    page_number: int
    x0: float
    y0: float
    x1: float
    y1: float
    font_size: float = 11.0
    is_bold: bool = False
    is_italic: bool = False
    font_name: str = ""
    source: str = "digital"  # "digital" | "ocr"
    ocr_confidence: Optional[float] = None
    column_index: int = 0
    right_aligned_text: Optional[str] = None
    text_color: int = 0
    has_decoration: bool = False

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)

    @property
    def width(self) -> float:
        return max(1.0, self.x1 - self.x0)

    @property
    def y_center(self) -> float:
        return (self.y0 + self.y1) / 2.0


@dataclass
class TableRegion:
    page_number: int
    x0: float
    y0: float
    x1: float
    y1: float
    rows: List[List[str]] = field(default_factory=list)


@dataclass
class PageExtraction:
    page_number: int
    width: float
    height: float
    extraction_method: str = "none"  # "digital" | "ocr" | "hybrid" | "none"
    extraction_status: str = "completed"  # "completed" | "failed" | "skipped"
    ocr_confidence: Optional[float] = None
    raw_text_length: int = 0
    lines: List[TextLine] = field(default_factory=list)
    tables: List[TableRegion] = field(default_factory=list)
    error_message: Optional[str] = None
    gemini_page: Optional[dict] = None


@dataclass
class ExtractedVariant:
    variant_name: str
    price_rupees: float
    price_paise: int


@dataclass
class ExtractedItem:
    name: str
    category_name: str
    source_page: int
    description: Optional[str] = None
    price_rupees: Optional[float] = None
    price_paise: Optional[int] = None
    currency: Optional[str] = None
    is_unclassified: bool = False
    is_veg: Optional[bool] = None
    spice_level: Optional[str] = None
    serving_size: Optional[str] = None
    item_code: Optional[str] = None
    variants: List[ExtractedVariant] = field(default_factory=list)
    confidence: float = 0.0
    name_confidence: float = 0.0
    price_confidence: float = 0.0
    category_confidence: float = 0.0
    validation_flags: List[str] = field(default_factory=list)
    duplicate_group_id: Optional[str] = None


@dataclass
class ExtractedCategory:
    name: str
    confidence: float
    source_page: int
    is_unclassified: bool = False
    items: List[ExtractedItem] = field(default_factory=list)


@dataclass
class ExtractionResult:
    total_pages: int
    processed_pages: int
    pages: List[PageExtraction] = field(default_factory=list)
    categories: List[ExtractedCategory] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    timings_ms: Dict[str, float] = field(default_factory=dict)
    parser_engine: str = "hybrid_local"
    structured_menu: Optional[dict] = None
