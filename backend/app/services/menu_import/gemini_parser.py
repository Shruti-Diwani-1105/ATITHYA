from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import fitz
import httpx
from pydantic import BaseModel, Field, ValidationError

from backend.app.config import settings
from backend.app.services.menu_import.menu_parser import (
    UNCLASSIFIED_CATEGORY,
    _NON_VEG_RE,
    _VEG_EVIDENCE_RE,
)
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

GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_OFFLINE_COOLDOWN_LOCK = threading.Lock()
_OFFLINE_COOLDOWN_UNTIL: Dict[Tuple[str, str], float] = {}
_MODEL_COOLDOWN_LOCK = threading.Lock()
_MODEL_COOLDOWN_UNTIL: Dict[Tuple[str, str], float] = {}
_RETRY_DELAY_RE = re.compile(
    r'(?:retryDelay["\']?\s*:\s*["\']|retry\s+in\s+)(\d+(?:\.\d+)?)s?',
    re.IGNORECASE,
)

# Strict defense-in-depth patterns for non-menu chrome (never match valid dish names)
_URL_ONLY_RE = re.compile(r"^(?:https?://|www\.)\S+(?:\s+\d+/\d+)?$", re.IGNORECASE)
_EMAIL_ONLY_RE = re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$")
_PHONE_ONLY_RE = re.compile(
    r"^(?:(?:tel|phone|mob|mobile|call|helpline|contact)\s*[:.]?\s*)?(?:\+?\d[\d\s().-]{7,}\d)$",
    re.IGNORECASE,
)
_CHROME_TEXT_RE = re.compile(
    r"^(?:"
    r"page\s+\d+(?:\s*(?:of|/)\s*\d+)?|"
    r"\d+/\d+|"
    r"©.*|copyright\b.*|"
    r"(?:gstin|fssai|cin)\s*[:#-]?\s*[A-Z0-9\s/-]{6,}|"
    r"\*?\s*all\s+government\s+taxes\s+as\s+applicable.*|"
    r"t\s*&\s*c\s*apply.*|"
    r"images\s+(?:are\s+)?for\s+reference\s+purpose\s+only.*|"
    r"we\s+don'?t\s+levy\s+any\s+service\s+charge.*|"
    r"all\s+prices\s+are\s+in\b.*|"
    r"food\s+menu\s+pages\s+\d+.*fliphtml5.*|"
    r"#\s*[A-Za-z0-9_]{3,}"
    r")$",
    re.IGNORECASE,
)
_TRAILING_PRICE_IN_NAME_RE = re.compile(
    rf"^(?P<clean>.+?)\s*(?:[-\u2013\u2014:|.]+\s*|\s+)"
    rf"(?:{CURRENCY_PREFIX_RE_STR}\s*)?(?P<num>{NUMBER_TOKEN_RE_STR})"
    rf"(?:\s*{CURRENCY_SUFFIX_RE_STR})?\s*{PRICE_TERMINATOR_RE_STR}$",
    re.IGNORECASE,
)
_MERGED_MULTI_ITEM_NAME_RE = re.compile(
    rf"\n.+\b\d{{2,5}}(?:\.\d{{1,2}})?\b",
    re.MULTILINE,
)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.DOTALL)

_SYSTEM_PROMPT = (
    "You are an intelligent, universal restaurant menu document parser.\n"
    "Analyze the provided menu page image (and any embedded text spans) as a completely "
    "independent document. Do NOT assume any fixed restaurant type, cuisine, category list, "
    "hierarchy, currency, or layout template.\n\n"
    "CORE RESPONSIBILITIES:\n"
    "1. VISUAL & STRUCTURAL UNDERSTANDING: Inspect typography, font size, weight, spacing, "
    "alignment, columns, tables, boxes, and dietary symbols to determine how headings, "
    "subcategories, items, descriptions, prices, currencies, and variants belong together.\n"
    "2. ADAPTIVE HIERARCHY: Preserve the structure actually present on this page:\n"
    "   - If items belong to a visible category heading, use section_type='category' with "
    "exact category_name.\n"
    "   - If a category visibly contains nested subheadings, populate subcategories; otherwise "
    "put items directly in section.items.\n"
    "   - If items appear at the top of this page before any heading and visually continue "
    "from the previous page, use section_type='continues_previous' with category_name=null.\n"
    "   - If genuine dishes appear with no heading (e.g., a menu without category headings) or "
    "unclear category ownership, use section_type='unassigned' with category_name=null. NEVER "
    "invent a category heading.\n"
    "   - Ignore any short tagline/intro sentence immediately below a section heading as dish "
    "content; keep the heading as the category name.\n"
    "3. STRICT NON-MENU EXCLUSION: Completely exclude logos, brand slogans, hashtags, food "
    "photos, decorative icons, welcome/about-us stories, addresses, phone numbers, emails, "
    "opening hours, websites/URLs, social links, viewer print headers/footers, page numbers, "
    "tax/service-charge notices, terms/conditions, and copyright notices. Never emit non-menu "
    "content inside sections. If a page contains both non-menu and menu content, extract ONLY "
    "the menu content. If the page has no menu items at all, set contains_menu_content=false "
    "and sections=[].\n"
    "4. ACCURATE DISH & PRICE EXTRACTION (SCANNED & DIGITAL IMAGES):\n"
    "   - Carefully trace visual layout across rows, wide whitespace gaps, boxed cards, and columns so every dish aligns to its true price(s).\n"
    "   - Keep multi-line ingredient notes or smaller/italic flavor subtitles directly below a dish title inside that parent dish's 'description' — NEVER emit a subtitle/topping/description line as its own separate dish without a price.\n"
    "   - Keep every genuine dish as a separate item. Never merge adjacent dishes or truncate names.\n"
    "   - Keep prices strictly in 'price' or 'variants', never inside 'name'.\n"
    "   - For a single standard dish price, set price=<number> and variants=[] (do not create a dummy 'Standard' variant).\n"
    "   - If a dish has multiple sizes/portions/options (e.g., columns, slash prices like 441/469 or Veg./Chicken, labeled choices), set price=null and populate 'variants' with each option's variant_name and numeric price.\n"
    "   - If a dish genuinely has no price or uses text like 'Market Price', 'Seasonal', 'M.P.', or 'On Request', set price=null and variants=[] (NEVER output 0 or guess a price).\n"
    "   - Set dietary to 'veg', 'non_veg', or 'unknown' based solely on visible symbols/dot icons/text.\n"
    "   - Flag uncertain fields in uncertain_fields (e.g., ['price'] or ['name']) only when genuinely unclear.\n"
    "   - COMPACT OUTPUT: Omit item keys whose value is null or empty [] (such as empty variants, null descriptions/spice_level/serving_size/item_code, empty uncertain_fields, or item currency when matching detected_currency).\n\n"
    "OUTPUT VALID JSON ONLY matching this exact schema:\n"
    "{\n"
    '  "page_number": <integer>,\n'
    '  "contains_menu_content": <boolean>,\n'
    '  "detected_currency": <string or null>,\n'
    '  "excluded_non_menu_types": [<string>, ...],\n'
    '  "sections": [\n'
    "    {\n"
    '      "section_type": "category" | "continues_previous" | "unassigned",\n'
    '      "category_name": <string or null>,\n'
    '      "confidence": <number 0.0-1.0>,\n'
    '      "items": [\n'
    "        {\n"
    '          "name": <string>,\n'
    '          "description": <string or null>,\n'
    '          "price": <number or null>,\n'
    '          "currency": <string or null>,\n'
    '          "variants": [{"variant_name": <string>, "price": <number>}],\n'
    '          "dietary": "veg" | "non_veg" | "unknown",\n'
    '          "spice_level": <string or null>,\n'
    '          "serving_size": <string or null>,\n'
    '          "item_code": <string or null>,\n'
    '          "source_page": <integer>,\n'
    '          "confidence": <number 0.0-1.0>,\n'
    '          "uncertain_fields": [<string>]\n'
    "        }\n"
    "      ],\n"
    '      "subcategories": [\n'
    "        {\n"
    '          "name": <string>,\n'
    '          "confidence": <number 0.0-1.0>,\n'
    '          "items": [<same item object>]\n'
    "        }\n"
    "      ]\n"
    "    }\n"
    "  ]\n"
    "}\n"
)


class GeminiUnavailableError(RuntimeError):
    """Raised when Gemini API cannot be reached, lacks credentials, or denies access."""


class GeminiTransientError(GeminiUnavailableError):
    """Raised when Gemini hits temporary rate limits (429), high demand (503), or timeouts."""

    def __init__(self, message: str, retry_after_s: Optional[float] = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s


class GeminiExtractionError(RuntimeError):
    """Raised when Gemini returns invalid/unparseable extraction output for a page."""


class GeminiVariantSchema(BaseModel):
    variant_name: str = ""
    price: Optional[float] = None


class GeminiItemSchema(BaseModel):
    name: str = Field(..., min_length=1, max_length=300)
    description: Optional[str] = None
    price: Optional[float] = None
    currency: Optional[str] = None
    variants: List[GeminiVariantSchema] = Field(default_factory=list)
    dietary: str = "unknown"
    spice_level: Optional[str] = None
    serving_size: Optional[str] = None
    item_code: Optional[str] = None
    source_page: int = 1
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    uncertain_fields: List[str] = Field(default_factory=list)


class GeminiSubcategorySchema(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    confidence: float = Field(default=0.88, ge=0.0, le=1.0)
    items: List[GeminiItemSchema] = Field(default_factory=list)


class GeminiSectionSchema(BaseModel):
    section_type: str = "category"  # "category" | "continues_previous" | "unassigned"
    category_name: Optional[str] = None
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    items: List[GeminiItemSchema] = Field(default_factory=list)
    subcategories: List[GeminiSubcategorySchema] = Field(default_factory=list)


class GeminiPageExtractionSchema(BaseModel):
    page_number: int = 1
    contains_menu_content: bool = True
    detected_currency: Optional[str] = None
    excluded_non_menu_types: List[str] = Field(default_factory=list)
    sections: List[GeminiSectionSchema] = Field(default_factory=list)


def resolve_gemini_api_key() -> Optional[str]:
    """Resolve Gemini API key from environment, Settings, or project .env without stale caching."""
    key = (os.environ.get("GEMINI_API_KEY") or settings.GEMINI_API_KEY or "").strip()
    if key:
        return key
    env_path = Path(__file__).resolve().parents[3] / ".env"
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "GEMINI_API_KEY":
                cleaned = v.strip().strip('"').strip("'")
                if cleaned:
                    return cleaned
    return None


def is_gemini_enabled() -> bool:
    return bool(settings.GEMINI_ENABLED and resolve_gemini_api_key())


def _candidate_models() -> List[str]:
    primary = (os.environ.get("GEMINI_MODEL") or settings.GEMINI_MODEL or "gemini-3.1-flash-lite").strip()
    raw_fb = os.environ.get("GEMINI_FALLBACK_MODELS") or settings.GEMINI_FALLBACK_MODELS or ""
    out: List[str] = []
    for name in [primary, *[part.strip() for part in raw_fb.split(",") if part.strip()]]:
        clean = name.removeprefix("models/").strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def _render_page_jpeg_b64(fitz_page: fitz.Page, high_detail: bool = False) -> Tuple[str, float, float]:
    """Render PDF page into an adaptive high-legibility JPEG encoded as base64."""
    rect = fitz_page.rect
    w, h = float(rect.width), float(rect.height)
    max_dim = max(1.0, w, h)
    if high_detail:
        zoom = max(1.6, min(2.4, 1550.0 / max_dim))
        quality = 83
    else:
        zoom = max(1.4, min(2.1, 1350.0 / max_dim))
        quality = 80
    pix = fitz_page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    jpeg_bytes = pix.tobytes("jpeg", jpg_quality=quality)
    return base64.b64encode(jpeg_bytes).decode("ascii"), w, h


def _format_embedded_hints(
    digital_lines: Optional[List[TextLine]],
    tables: Optional[List[TableRegion]],
) -> str:
    """Format lossless embedded text/table hints cleanly without imposing ordering heuristics."""
    parts: List[str] = []
    if digital_lines:
        sorted_lines = sorted(digital_lines, key=lambda ln: (round(ln.y0, 1), round(ln.x0, 1)))
        line_texts = [
            f"[y={ln.y0:.0f},x={ln.x0:.0f}{',B' if ln.is_bold else ''},fs={ln.font_size:.0f}] {ln.text.strip()}"
            for ln in sorted_lines[:220]
            if ln.text and ln.text.strip()
        ]
        if line_texts:
            joined = "\n".join(line_texts)[:6500]
            parts.append(
                "EMBEDDED DIGITAL TEXT (use for exact spelling, accents, codes, and numbers; "
                "use the page image for visual grouping, columns, icons, and excluding non-menu elements):\n"
                + joined
            )
    if tables:
        tbl_lines: List[str] = []
        for tbl in tables[:6]:
            for row in tbl.rows[:60]:
                cleaned = " | ".join((cell or "").strip() for cell in row)
                if cleaned.strip(" |"):
                    tbl_lines.append(cleaned)
        if tbl_lines:
            parts.append("DETECTED TABLE CELLS:\n" + "\n".join(tbl_lines)[:3000])
    return "\n\n".join(parts)


def _strip_json_fences(raw_text: str) -> str:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _parse_gemini_json_response(resp_json: dict, page_number: int) -> GeminiPageExtractionSchema:
    candidates = resp_json.get("candidates") or []
    if not candidates:
        raise GeminiExtractionError(f"Page {page_number}: Gemini returned no response candidates.")
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    text_chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
    raw_text = "\n".join(text_chunks).strip()
    if not raw_text:
        finish_reason = candidates[0].get("finishReason")
        raise GeminiExtractionError(f"Page {page_number}: Empty text response (finishReason={finish_reason}).")
    cleaned = _strip_json_fences(raw_text)
    try:
        parsed_obj = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise GeminiExtractionError(f"Page {page_number}: Invalid JSON from Gemini: {exc}") from exc
    if isinstance(parsed_obj, list):
        parsed_obj = {"page_number": page_number, "contains_menu_content": bool(parsed_obj), "sections": parsed_obj}
    if not isinstance(parsed_obj, dict):
        raise GeminiExtractionError(f"Page {page_number}: Expected JSON object root from Gemini.")
    parsed_obj.setdefault("page_number", page_number)
    try:
        validated = GeminiPageExtractionSchema.model_validate(parsed_obj)
    except ValidationError as exc:
        raise GeminiExtractionError(f"Page {page_number}: Schema validation failed: {exc}") from exc
    validated.page_number = page_number
    return validated


def _is_offline_cooled_down(api_key: str) -> bool:
    sig = (api_key, getattr(httpx.post, "__module__", ""))
    with _OFFLINE_COOLDOWN_LOCK:
        until = _OFFLINE_COOLDOWN_UNTIL.get(sig, 0.0)
    return time.monotonic() < until


def _mark_offline_cooldown(api_key: str, seconds: float = 20.0) -> None:
    sig = (api_key, getattr(httpx.post, "__module__", ""))
    with _OFFLINE_COOLDOWN_LOCK:
        _OFFLINE_COOLDOWN_UNTIL[sig] = time.monotonic() + seconds


def _mark_model_cooldown(model_name: str, seconds: float) -> None:
    sig = (model_name, getattr(httpx.post, "__module__", ""))
    with _MODEL_COOLDOWN_LOCK:
        _MODEL_COOLDOWN_UNTIL[sig] = time.monotonic() + max(0.0, seconds)


def _clear_transient_model_cooldowns() -> None:
    mod = getattr(httpx.post, "__module__", "")
    now = time.monotonic()
    with _MODEL_COOLDOWN_LOCK:
        for sig, until in list(_MODEL_COOLDOWN_UNTIL.items()):
            # Keep long 404 blacklists (3600s); clear short 429/503 cooldowns before recovery
            if sig[1] == mod and (until - now) < 600.0:
                _MODEL_COOLDOWN_UNTIL.pop(sig, None)


def _ordered_healthy_models() -> List[str]:
    candidates = _candidate_models()
    mod = getattr(httpx.post, "__module__", "")
    now = time.monotonic()
    healthy: List[str] = []
    cooled_transient: List[Tuple[float, str]] = []
    with _MODEL_COOLDOWN_LOCK:
        for m in candidates:
            until = _MODEL_COOLDOWN_UNTIL.get((m, mod), 0.0)
            if until <= now:
                healthy.append(m)
            elif (until - now) < 600.0:
                cooled_transient.append((until, m))
    if healthy:
        return healthy
    if cooled_transient:
        cooled_transient.sort(key=lambda pair: pair[0])
        return [m for _, m in cooled_transient]
    return candidates


def _post_gemini_request(
    url: str,
    api_key: str,
    payload: dict,
    timeout_s: float,
    http_client: Optional[httpx.Client] = None,
) -> httpx.Response:
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    if http_client is not None and getattr(httpx.post, "__module__", "").startswith("httpx"):
        return http_client.post(url, headers=headers, json=payload, timeout=timeout_s)
    return httpx.post(url, headers=headers, json=payload, timeout=timeout_s)


def _extract_retry_delay_seconds(resp: httpx.Response) -> Optional[float]:
    """Parse Retry-After header or Gemini JSON retryDelay seconds when rate-limited."""
    hdr = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
    if hdr:
        try:
            return max(0.0, float(hdr.strip()))
        except ValueError:
            pass
    m = _RETRY_DELAY_RE.search(resp.text or "")
    if m:
        try:
            return max(0.0, float(m.group(1)))
        except ValueError:
            pass
    return None


def _request_gemini_page(
    api_key: str,
    page_number: int,
    total_pages: int,
    image_b64: str,
    hints_text: str,
    timeout_s: float,
    require_gemini: bool = False,
    http_client: Optional[httpx.Client] = None,
) -> GeminiPageExtractionSchema:
    """Call Gemini REST generateContent with model health routing, MINIMAL thinking, and strict schema validation."""
    user_instruction = (
        f"Extract the food/beverage menu structure from page {page_number} of {total_pages}. "
        f"Set page_number={page_number} and source_page={page_number} on every item."
    )
    if hints_text:
        user_instruction = f"{user_instruction}\n\n{hints_text}"

    models = _ordered_healthy_models()
    last_unavailable_err: Optional[Exception] = None
    last_parse_err: Optional[Exception] = None
    saw_transient = False
    max_retry_hint: Optional[float] = None

    for model_name in models:
        url = f"{GEMINI_API_BASE_URL}/models/{model_name}:generateContent"
        use_minimal_thinking = "gemini-3" in model_name.lower() and "image" not in model_name.lower()
        for attempt in range(2):
            prompt_text = user_instruction
            if attempt > 0 and last_parse_err is not None:
                prompt_text += "\n\nIMPORTANT: Respond with strictly valid JSON matching the requested schema."
            gen_cfg: Dict[str, Any] = {
                "responseMimeType": "application/json",
                "temperature": 0.0,
                "maxOutputTokens": 12288,
            }
            if use_minimal_thinking:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
            payload = {
                "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt_text},
                            {"inlineData": {"mimeType": "image/jpeg", "data": image_b64}},
                        ],
                    }
                ],
                "generationConfig": gen_cfg,
            }
            try:
                resp = _post_gemini_request(
                    url=url,
                    api_key=api_key,
                    payload=payload,
                    timeout_s=timeout_s,
                    http_client=http_client,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError, OSError) as exc:
                last_unavailable_err = exc
                if not require_gemini:
                    _mark_offline_cooldown(api_key)
                raise GeminiUnavailableError(
                    f"Gemini network unavailable on page {page_number}: {exc}"
                ) from exc
            except httpx.TimeoutException as exc:
                saw_transient = True
                last_unavailable_err = exc
                _mark_model_cooldown(model_name, 20.0)
                break

            if resp.status_code in (401, 403):
                if not require_gemini:
                    _mark_offline_cooldown(api_key)
                raise GeminiUnavailableError(
                    f"Gemini authentication/permission failed ({resp.status_code}): {resp.text[:200]}"
                )
            if resp.status_code == 404:
                last_unavailable_err = GeminiUnavailableError(f"Model {model_name} unavailable (404)")
                _mark_model_cooldown(model_name, 3600.0)
                break
            if resp.status_code == 400 and use_minimal_thinking and "thinking" in resp.text.lower():
                use_minimal_thinking = False
                continue
            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                saw_transient = True
                hint = _extract_retry_delay_seconds(resp)
                if hint is not None:
                    max_retry_hint = max(max_retry_hint or 0.0, hint)
                _mark_model_cooldown(
                    model_name,
                    max(10.0, min(30.0, hint if hint is not None else (20.0 if resp.status_code >= 500 else 12.0))),
                )
                last_unavailable_err = GeminiTransientError(
                    f"Gemini temporary HTTP {resp.status_code}: {resp.text[:200]}",
                    retry_after_s=hint,
                )
                # Switch immediately to next healthy fallback model rather than sleeping on overloaded model
                break
            if resp.status_code >= 400:
                raise GeminiExtractionError(
                    f"Page {page_number}: Gemini HTTP {resp.status_code}: {resp.text[:250]}"
                )

            try:
                return _parse_gemini_json_response(resp.json(), page_number=page_number)
            except GeminiExtractionError as exc:
                last_parse_err = exc
                if attempt == 0:
                    continue
                raise

    if last_parse_err is not None and last_unavailable_err is None:
        raise last_parse_err
    if saw_transient:
        raise GeminiTransientError(
            f"Gemini unavailable for page {page_number}: {last_unavailable_err}",
            retry_after_s=max_retry_hint,
        )
    raise GeminiUnavailableError(f"Gemini unavailable for page {page_number}: {last_unavailable_err}")


def _is_non_menu_artifact(text: str) -> bool:
    """Return True strictly for obvious non-menu chrome/contact/URL/legal strings."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if _URL_ONLY_RE.match(cleaned) or _EMAIL_ONLY_RE.match(cleaned) or _PHONE_ONLY_RE.match(cleaned):
        return True
    if _CHROME_TEXT_RE.match(cleaned):
        return True
    return False


def _clean_item_name_and_price(
    raw_name: str,
    price: Optional[float],
    variants: List[GeminiVariantSchema],
) -> Tuple[str, List[str]]:
    """Strip accidentally appended price from dish name and flag anomalies without dropping dishes."""
    name = re.sub(r"\s+", " ", (raw_name or "")).strip()
    flags: List[str] = []

    if "\n" in (raw_name or "") and _MERGED_MULTI_ITEM_NAME_RE.search(raw_name):
        flags.append("possible_merged_item")

    m = _TRAILING_PRICE_IN_NAME_RE.match(name)
    if m:
        clean_prefix = m.group("clean").strip(" -–—:|.")
        try:
            trail_num = float(m.group("num").replace(",", ""))
        except ValueError:
            trail_num = None
        if clean_prefix and trail_num is not None:
            matches_price = price is not None and abs(price - trail_num) < 0.01
            matches_var = any(v.price is not None and abs(v.price - trail_num) < 0.01 for v in variants)
            if matches_price or matches_var:
                name = clean_prefix

    return name, flags


def _sanitize_category_name(raw_name: Optional[str]) -> Optional[str]:
    if not raw_name:
        return None
    cleaned = re.sub(r"\s+", " ", raw_name).strip()
    if not cleaned or len(cleaned) > 120:
        return None
    if _is_non_menu_artifact(cleaned) or PRICE_ONLY_RE.match(cleaned):
        return None
    if not any(ch.isalpha() for ch in cleaned):
        return None
    return cleaned[:100]


def _resolve_dietary(raw_dietary: str, cat_name: str, item_name: str, desc: Optional[str]) -> Optional[bool]:
    d = (raw_dietary or "unknown").strip().lower()
    if d == "veg":
        return True
    if d in ("non_veg", "non-veg", "nonveg"):
        return False
    combined = f"{item_name} {desc or ''} {cat_name}"
    if _NON_VEG_RE.search(combined):
        return False
    if _VEG_EVIDENCE_RE.search(combined):
        return True
    return None


def _build_extracted_item(
    raw_item: GeminiItemSchema,
    category_name: str,
    category_conf: float,
    is_unclassified: bool,
    page_number: int,
    page_currency: Optional[str],
) -> Optional[ExtractedItem]:
    if _is_non_menu_artifact(raw_item.name):
        return None

    clean_name, extra_flags = _clean_item_name_and_price(
        raw_item.name, raw_item.price, raw_item.variants
    )
    if not clean_name or _is_non_menu_artifact(clean_name) or PRICE_ONLY_RE.match(clean_name):
        return None

    desc = re.sub(r"\s+", " ", (raw_item.description or "")).strip() or None
    if desc and _is_non_menu_artifact(desc):
        desc = None

    variants_out: List[ExtractedVariant] = []
    for var in raw_item.variants or []:
        vname = re.sub(r"\s+", " ", (var.variant_name or "")).strip()
        if not vname or var.price is None or var.price < 0 or var.price > 500000:
            continue
        vp = int(round(var.price * 100))
        variants_out.append(ExtractedVariant(variant_name=vname[:80], price_rupees=round(vp / 100.0, 2), price_paise=vp))

    price_paise: Optional[int] = None
    price_rupees: Optional[float] = None
    if raw_item.price is not None and 0 <= raw_item.price <= 500000:
        price_paise = int(round(raw_item.price * 100))
        price_rupees = round(price_paise / 100.0, 2)
        if (
            len(variants_out) == 1
            and variants_out[0].price_paise == price_paise
            and variants_out[0].variant_name.casefold() in ("standard", "regular", "default", "normal", "single")
        ):
            variants_out = []
    elif variants_out:
        price_paise = variants_out[0].price_paise
        price_rupees = variants_out[0].price_rupees

    flags: List[str] = list(extra_flags)
    if is_unclassified:
        flags.append("unclassified_category")
    elif category_conf < 0.65:
        flags.append("uncertain_category")

    if price_paise is None:
        flags.append("missing_price")
        price_conf = 0.0
    elif "price" in (raw_item.uncertain_fields or []):
        price_conf = 0.60
    else:
        price_conf = 0.95

    for uf in raw_item.uncertain_fields or []:
        if uf == "category" and "uncertain_category" not in flags and not is_unclassified:
            flags.append("uncertain_category")

    name_conf = float(raw_item.confidence or 0.9)
    if is_unclassified or price_paise is None:
        overall_conf = round(min(name_conf, 0.55 if is_unclassified else 0.50), 3)
    else:
        overall_conf = round(0.50 * name_conf + 0.30 * price_conf + 0.20 * category_conf, 3)

    is_veg = _resolve_dietary(raw_item.dietary, category_name, clean_name, desc)
    currency = (raw_item.currency or page_currency or "").strip() or None

    return ExtractedItem(
        name=clean_name[:200],
        category_name=category_name,
        source_page=page_number,
        description=desc,
        price_rupees=price_rupees,
        price_paise=price_paise,
        currency=currency,
        is_unclassified=is_unclassified,
        is_veg=is_veg,
        spice_level=(raw_item.spice_level or "").strip()[:50] or None,
        serving_size=(raw_item.serving_size or "").strip()[:50] or None,
        item_code=(raw_item.item_code or "").strip()[:30] or None,
        variants=variants_out,
        confidence=overall_conf,
        name_confidence=round(name_conf, 3),
        price_confidence=round(price_conf, 3),
        category_confidence=round(category_conf, 3),
        validation_flags=flags,
    )


def _merge_subcategory_name(parent_name: str, sub_name: str) -> str:
    if parent_name.casefold() in sub_name.casefold():
        return sub_name[:100]
    return f"{parent_name} - {sub_name}"[:100]


def stitch_gemini_pages_to_catalog(
    page_schemas: List[GeminiPageExtractionSchema],
) -> Tuple[List[ExtractedCategory], dict]:
    """
    Validate and stitch per-page adaptive Gemini extractions across pages into:
    1) ATITHYA ExtractedCategory list compatible with FoodCategory/MenuItem import persistence, and
    2) An adaptive nested JSON representation preserving categories, optional subcategories, and currencies.
    """
    categories_map: Dict[str, ExtractedCategory] = {}
    adaptive_categories: List[dict] = []
    adaptive_cat_lookup: Dict[str, dict] = {}
    unassigned_adaptive: List[dict] = []
    detected_currencies: List[str] = []
    excluded_summary: List[dict] = []

    last_active_category: Optional[str] = None
    last_active_conf: float = 0.85

    def _get_or_create_cat(
        name: str,
        conf: float,
        page_num: int,
        is_unclassified: bool = False,
        register_adaptive: bool = True,
    ) -> ExtractedCategory:
        key = name.strip().casefold()
        existing = categories_map.get(key)
        if existing is None:
            existing = ExtractedCategory(
                name=name,
                confidence=round(conf, 3),
                source_page=page_num,
                is_unclassified=is_unclassified,
            )
            categories_map[key] = existing
        if register_adaptive and not is_unclassified and key not in adaptive_cat_lookup:
            cat_node = {
                "name": name,
                "confidence": round(conf, 3),
                "source_page": page_num,
                "items": [],
                "subcategories": [],
            }
            adaptive_categories.append(cat_node)
            adaptive_cat_lookup[key] = cat_node
        return existing

    def _ensure_adaptive_cat(name: str, conf: float, page_num: int) -> dict:
        key = name.strip().casefold()
        node = adaptive_cat_lookup.get(key)
        if node is None:
            node = {
                "name": name,
                "confidence": round(conf, 3),
                "source_page": page_num,
                "items": [],
                "subcategories": [],
            }
            adaptive_categories.append(node)
            adaptive_cat_lookup[key] = node
        return node

    def _item_to_adaptive_dict(it: ExtractedItem) -> dict:
        return {
            "name": it.name,
            "description": it.description,
            "price": it.price_rupees,
            "currency": it.currency,
            "variants": [{"variant_name": v.variant_name, "price": v.price_rupees} for v in it.variants],
            "dietary": "veg" if it.is_veg is True else ("non_veg" if it.is_veg is False else "unknown"),
            "spice_level": it.spice_level,
            "serving_size": it.serving_size,
            "item_code": it.item_code,
            "source_page": it.source_page,
            "confidence": it.confidence,
            "validation_flags": list(it.validation_flags),
        }

    for p_schema in sorted(page_schemas, key=lambda p: p.page_number):
        if p_schema.excluded_non_menu_types:
            excluded_summary.append(
                {"page": p_schema.page_number, "types": list(p_schema.excluded_non_menu_types)}
            )
        if not p_schema.contains_menu_content or not p_schema.sections:
            continue

        if p_schema.detected_currency and p_schema.detected_currency not in detected_currencies:
            detected_currencies.append(p_schema.detected_currency)

        for sec in p_schema.sections:
            stype = (sec.section_type or "category").strip().lower()
            clean_cat = _sanitize_category_name(sec.category_name)

            if stype == "continues_previous" and last_active_category:
                target_cat_name = last_active_category
                target_conf = last_active_conf
                is_unclass = False
            elif stype == "category" and clean_cat:
                target_cat_name = clean_cat
                target_conf = float(sec.confidence or 0.9)
                is_unclass = False
                last_active_category = target_cat_name
                last_active_conf = target_conf
            else:
                # Preserve genuine dishes even when no heading exists without inventing a category name
                target_cat_name = UNCLASSIFIED_CATEGORY
                target_conf = 0.35
                is_unclass = True
                last_active_category = None

            direct_items_built: List[ExtractedItem] = []
            for raw_it in sec.items or []:
                built = _build_extracted_item(
                    raw_item=raw_it,
                    category_name=target_cat_name,
                    category_conf=target_conf,
                    is_unclassified=is_unclass,
                    page_number=p_schema.page_number,
                    page_currency=p_schema.detected_currency,
                )
                if built is None:
                    continue
                if built.currency and built.currency not in detected_currencies:
                    detected_currencies.append(built.currency)
                direct_items_built.append(built)

            if direct_items_built:
                cat_obj = _get_or_create_cat(
                    target_cat_name, target_conf, p_schema.page_number, is_unclassified=is_unclass
                )
                cat_obj.items.extend(direct_items_built)
                if is_unclass:
                    unassigned_adaptive.extend(_item_to_adaptive_dict(it) for it in direct_items_built)
                else:
                    adaptive_cat_lookup[target_cat_name.strip().casefold()]["items"].extend(
                        _item_to_adaptive_dict(it) for it in direct_items_built
                    )

            for sub in sec.subcategories or []:
                clean_sub = _sanitize_category_name(sub.name)
                sub_conf = float(sub.confidence or target_conf)
                if not is_unclass and clean_sub:
                    flat_cat_name = _merge_subcategory_name(target_cat_name, clean_sub)
                    sub_unclass = False
                else:
                    flat_cat_name = target_cat_name
                    sub_unclass = is_unclass

                sub_items_built: List[ExtractedItem] = []
                for raw_it in sub.items or []:
                    built = _build_extracted_item(
                        raw_item=raw_it,
                        category_name=flat_cat_name,
                        category_conf=sub_conf,
                        is_unclassified=sub_unclass,
                        page_number=p_schema.page_number,
                        page_currency=p_schema.detected_currency,
                    )
                    if built is None:
                        continue
                    if built.currency and built.currency not in detected_currencies:
                        detected_currencies.append(built.currency)
                    sub_items_built.append(built)

                if sub_items_built:
                    is_nested_sub = bool(not is_unclass and clean_sub)
                    _get_or_create_cat(
                        flat_cat_name,
                        sub_conf,
                        p_schema.page_number,
                        is_unclassified=sub_unclass,
                        register_adaptive=not is_nested_sub,
                    ).items.extend(sub_items_built)
                    if is_nested_sub:
                        parent_node = _ensure_adaptive_cat(target_cat_name, target_conf, p_schema.page_number)
                        parent_node["subcategories"].append(
                            {
                                "name": clean_sub,
                                "confidence": round(sub_conf, 3),
                                "items": [_item_to_adaptive_dict(it) for it in sub_items_built],
                            }
                        )
                    else:
                        unassigned_adaptive.extend(_item_to_adaptive_dict(it) for it in sub_items_built)

    flat_categories = [c for c in categories_map.values() if c.items]
    structured_menu = {
        "detected_currencies": detected_currencies,
        "categories": adaptive_categories,
        "unassigned_items": unassigned_adaptive,
        "excluded_non_menu_pages": excluded_summary,
    }
    return flat_categories, structured_menu


def _schema_to_synthetic_lines(schema: GeminiPageExtractionSchema) -> List[TextLine]:
    """Build lightweight TextLine entries from validated Gemini items for raw_text/preview telemetry."""
    lines: List[TextLine] = []
    y = 40.0
    for sec in schema.sections:
        if sec.category_name:
            lines.append(
                TextLine(
                    text=sec.category_name,
                    page_number=schema.page_number,
                    x0=40.0,
                    y0=y,
                    x1=240.0,
                    y1=y + 14.0,
                    font_size=14.0,
                    is_bold=True,
                    source="digital",
                )
            )
            y += 18.0
        all_sec_items = list(sec.items or []) + [it for s in (sec.subcategories or []) for it in (s.items or [])]
        for it in all_sec_items:
            p_txt = f"  {it.price}" if it.price is not None else ""
            lines.append(
                TextLine(
                    text=f"{it.name}{p_txt}",
                    page_number=schema.page_number,
                    x0=40.0,
                    y0=y,
                    x1=420.0,
                    y1=y + 12.0,
                    font_size=11.0,
                    source="digital",
                )
            )
            y += 14.0
    return lines


def parse_pdf_with_gemini(
    raw_bytes: bytes,
    page_hints: Dict[int, dict],
    total_pages: int,
    cached_pages: Optional[Dict[int, PageExtraction]] = None,
    on_page_done: Optional[Callable[[PageExtraction, int, int], None]] = None,
    on_progress: Optional[Callable[[dict], None]] = None,
    require_gemini: bool = False,
) -> Tuple[List[PageExtraction], List[ExtractedCategory], dict, List[str]]:
    """
    Universal Gemini multimodal PDF parser.
    Renders pages lazily (probe first page before fanning out), emits real-time progress,
    preserves partial-failure caching semantics, and validates every response with Pydantic.
    """
    api_key = resolve_gemini_api_key()
    if not api_key:
        raise GeminiUnavailableError("GEMINI_API_KEY is not configured.")
    if not require_gemini and _is_offline_cooled_down(api_key):
        raise GeminiUnavailableError("Gemini offline cooldown active; using local hybrid parser.")

    timeout_s = float(settings.GEMINI_TIMEOUT_SECONDS or 45.0)
    pages_by_idx: Dict[int, PageExtraction] = {}
    schemas_by_idx: Dict[int, GeminiPageExtractionSchema] = {}
    errors: List[str] = []

    processed = 0
    digital_cnt = 0
    ocr_cnt = 0
    failed_cnt = 0
    items_so_far = 0
    pending_tasks: List[Tuple[int, int, float, float, str, str]] = []

    def _emit(stage: str, active: List[int]) -> None:
        if on_progress:
            on_progress(
                {
                    "total_pages": total_pages,
                    "completed_pages": processed,
                    "processing_pages": active,
                    "digital_pages": digital_cnt,
                    "ocr_pages": ocr_cnt,
                    "failed_pages": failed_cnt,
                    "items_extracted_so_far": items_so_far,
                    "current_stage": stage,
                }
            )

    for idx in range(total_pages):
        page_num = idx + 1
        if cached_pages and page_num in cached_pages and cached_pages[page_num].extraction_status == "completed":
            cached = cached_pages[page_num]
            pages_by_idx[idx] = cached
            if cached.gemini_page:
                schemas_by_idx[idx] = GeminiPageExtractionSchema.model_validate(cached.gemini_page)
                items_so_far += sum(
                    len(sec.items) + sum(len(s.items) for s in sec.subcategories)
                    for sec in schemas_by_idx[idx].sections
                )
            processed += 1
            if cached.extraction_method in ("ocr", "hybrid"):
                ocr_cnt += 1
            elif cached.extraction_method == "digital":
                digital_cnt += 1
            if on_page_done:
                on_page_done(cached, processed, total_pages)
            continue

        hint = page_hints.get(page_num) or {}
        if hint.get("failed_in_phase1"):
            page_res = PageExtraction(
                page_number=page_num,
                width=float(hint.get("width", 595.0)),
                height=float(hint.get("height", 842.0)),
                extraction_method="none",
                extraction_status="failed",
                error_message=hint.get("error") or f"Page {page_num} pre-extraction failed.",
            )
            pages_by_idx[idx] = page_res
            errors.append(f"Page {page_num}: {page_res.error_message}")
            processed += 1
            failed_cnt += 1
            if on_page_done:
                on_page_done(page_res, processed, total_pages)
            continue

        w = float(hint.get("width", 595.0))
        h = float(hint.get("height", 842.0))
        hints_text = _format_embedded_hints(hint.get("digital_lines"), hint.get("tables"))
        method = hint.get("method") or ("digital" if hint.get("digital_lines") or hint.get("tables") else "ocr")
        pending_tasks.append((idx, page_num, w, h, hints_text, method))

    if pending_tasks:
        active_pages = {t[1] for t in pending_tasks}
        _emit("Understanding menu layout with Gemini AI", sorted(active_pages))

        first_task = pending_tasks[0]
        rest_tasks = pending_tasks[1:]
        state_lock = threading.Lock()
        tl_state = threading.local()
        tl_docs: List[fitz.Document] = []
        tl_clients: List[httpx.Client] = []
        tl_lock = threading.Lock()

        def _get_thread_fitz() -> fitz.Document:
            doc_obj = getattr(tl_state, "doc", None)
            if doc_obj is None:
                doc_obj = fitz.open(stream=raw_bytes, filetype="pdf")
                tl_state.doc = doc_obj
                with tl_lock:
                    tl_docs.append(doc_obj)
            return doc_obj

        def _get_thread_http_client() -> Optional[httpx.Client]:
            if not getattr(httpx.post, "__module__", "").startswith("httpx"):
                return None
            cl_obj = getattr(tl_state, "http_client", None)
            if cl_obj is None:
                cl_obj = httpx.Client(timeout=timeout_s)
                tl_state.http_client = cl_obj
                with tl_lock:
                    tl_clients.append(cl_obj)
            return cl_obj

        def _process_one(task_tuple: Tuple[int, int, float, float, str, str]):
            idx, page_num, w, h, hints_text, method = task_tuple
            doc_obj = _get_thread_fitz()
            img_b64, rw, rh = _render_page_jpeg_b64(
                doc_obj[idx],
                high_detail=(method == "ocr" and not hints_text),
            )
            resolved_task = (idx, page_num, rw or w, rh or h, hints_text, method)
            schema = _request_gemini_page(
                api_key=api_key,
                page_number=page_num,
                total_pages=total_pages,
                image_b64=img_b64,
                hints_text=hints_text,
                timeout_s=timeout_s,
                require_gemini=require_gemini,
                http_client=_get_thread_http_client(),
            )
            return resolved_task, schema

        def _record_success(task_tuple, schema: GeminiPageExtractionSchema) -> None:
            nonlocal processed, digital_cnt, ocr_cnt, items_so_far
            idx, page_num, w, h, _, method = task_tuple
            with state_lock:
                syn_lines = _schema_to_synthetic_lines(schema)
                page_res = PageExtraction(
                    page_number=page_num,
                    width=w,
                    height=h,
                    extraction_method=method,
                    extraction_status="completed",
                    ocr_confidence=0.95 if method in ("ocr", "hybrid") else None,
                    raw_text_length=sum(len(l.text) for l in syn_lines),
                    lines=syn_lines,
                    tables=[],
                    gemini_page=schema.model_dump(),
                )
                pages_by_idx[idx] = page_res
                schemas_by_idx[idx] = schema
                processed += 1
                if method in ("ocr", "hybrid"):
                    ocr_cnt += 1
                else:
                    digital_cnt += 1
                items_so_far += sum(
                    len(sec.items) + sum(len(s.items) for s in sec.subcategories)
                    for sec in schema.sections
                )
                active_pages.discard(page_num)
                if on_page_done:
                    on_page_done(page_res, processed, total_pages)
                _emit("Understanding menu layout with Gemini AI", sorted(active_pages))

        def _record_failure(task_tuple, exc: Exception) -> None:
            nonlocal processed, failed_cnt
            idx, page_num, w, h, _, _ = task_tuple
            with state_lock:
                page_res = PageExtraction(
                    page_number=page_num,
                    width=w,
                    height=h,
                    extraction_method="none",
                    extraction_status="failed",
                    error_message=str(exc),
                )
                pages_by_idx[idx] = page_res
                errors.append(f"Page {page_num}: {exc}")
                processed += 1
                failed_cnt += 1
                active_pages.discard(page_num)
                if on_page_done:
                    on_page_done(page_res, processed, total_pages)
                _emit("Understanding menu layout with Gemini AI", sorted(active_pages))

        try:
            # Render and verify first page before fanning out across workers
            for first_attempt in range(3):
                try:
                    t_tuple, first_schema = _process_one(first_task)
                    _record_success(t_tuple, first_schema)
                    break
                except GeminiTransientError as exc:
                    if first_attempt < 2:
                        cooldown = min(18.0, max(6.0 if first_attempt == 0 else 12.0, (exc.retry_after_s or 6.0) + 0.5))
                        _emit(f"Waiting {cooldown:.0f}s before retrying Gemini on page {first_task[1]}", [first_task[1]])
                        time.sleep(cooldown)
                        _clear_transient_model_cooldowns()
                        continue
                    raise
                except GeminiUnavailableError:
                    raise
                except Exception as exc:
                    _record_failure(first_task, exc)
                    break

            transient_queue: List[Tuple[Tuple[int, int, float, float, str, str], GeminiTransientError]] = []
            if rest_tasks:
                workers = max(1, min(int(settings.GEMINI_MAX_CONCURRENT_PAGES or 4), len(rest_tasks)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = {pool.submit(_process_one, t): t for t in rest_tasks}
                    for fut in as_completed(futures):
                        t_orig = futures[fut]
                        try:
                            t_tuple, schema = fut.result()
                            _record_success(t_tuple, schema)
                        except GeminiTransientError as exc:
                            transient_queue.append((t_orig, exc))
                        except GeminiUnavailableError as exc:
                            _record_failure(t_orig, exc)
                        except Exception as exc:
                            _record_failure(t_orig, exc)

            # Sequential cooldown recovery for any pages hit by transient 429/503 spikes
            for recovery_round in range(2):
                if not transient_queue:
                    break
                hint_delays = [
                    (err.retry_after_s or 0.0) + 1.0
                    for _, err in transient_queue
                    if err.retry_after_s is not None
                ]
                cooldown = min(22.0, max([8.0 if recovery_round == 0 else 15.0, *hint_delays]))
                _emit(
                    f"Waiting {cooldown:.0f}s before retrying {len(transient_queue)} rate-limited page(s)",
                    sorted(t[1] for t, _ in transient_queue),
                )
                time.sleep(cooldown)
                _clear_transient_model_cooldowns()
                next_queue: List[Tuple[Tuple[int, int, float, float, str, str], GeminiTransientError]] = []
                for q_idx, (t_orig, _) in enumerate(transient_queue):
                    if q_idx > 0:
                        time.sleep(0.4)
                    try:
                        t_tuple, schema = _process_one(t_orig)
                        _record_success(t_tuple, schema)
                    except GeminiTransientError as exc:
                        next_queue.append((t_orig, exc))
                    except Exception as exc:
                        _record_failure(t_orig, exc)
                transient_queue = next_queue

            for t_orig, err in transient_queue:
                _record_failure(t_orig, err)
        finally:
            for cl_obj in tl_clients:
                try:
                    cl_obj.close()
                except Exception:
                    pass
            for w_doc in tl_docs:
                try:
                    w_doc.close()
                except Exception:
                    pass

    ordered_pages = [pages_by_idx[i] for i in range(total_pages)]
    ordered_schemas = [schemas_by_idx[i] for i in range(total_pages) if i in schemas_by_idx]

    if not ordered_schemas and failed_cnt > 0 and all("Gemini" in e for e in errors):
        raise GeminiUnavailableError("; ".join(errors))

    _emit("Validating & structuring extracted menu", [])
    categories, structured_menu = stitch_gemini_pages_to_catalog(ordered_schemas)
    return ordered_pages, categories, structured_menu, errors
