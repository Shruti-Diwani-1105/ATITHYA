import io
import os
import re
import subprocess
import tempfile
from typing import List, Optional, Tuple
from pypdf import PdfReader

try:
    import pypdfium2 as pdfium
except ImportError:
    pdfium = None


_NON_VEG_RE = re.compile(
    r"\b(non[\s-]*veg|chicken|mutton|fish|prawn|prawns|egg|lamb|crab|seafood)\b",
    re.IGNORECASE,
)
_NOISE_LINE_RE = re.compile(r"^(page\s+\d+|gst|fssai|phone|tel|mob|www\.|http)", re.IGNORECASE)

# Spell currency and dash characters as escapes so this source remains portable
# across Windows console encodings and PDFs that use Indian rupee symbols.
_PRICE_LINE_RE = re.compile(
    r"^(?P<name>.+?)\s*(?:[-\u2013\u2014\u00b7.:]+\s*|\t+|\s{2,}|\s+)(?:\u20b9|Rs\.?|INR)?\s*(?P<price>\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{1,5}(?:\.\d{1,2})?)(?:\s*/\s*\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)?\s*(?:/-)?$",
    re.IGNORECASE,
)
_STANDALONE_PRICE_RE = re.compile(
    r"^(?:\u20b9|Rs\.?|INR)?\s*(?P<price>\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{1,5}(?:\.\d{1,2})?)\s*(?:/-)?$",
    re.IGNORECASE,
)

_WIN_OCR_PS1 = r"""
param([string]$ImgPath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime] | Out-Null

$fs = [System.IO.File]::OpenRead($ImgPath)
$stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $stream.Dispose()
    $fs.Dispose()
    exit 2
}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$stream.Dispose()
$fs.Dispose()

$words = @()
foreach ($line in $result.Lines) {
    foreach ($w in $line.Words) {
        $words += [PSCustomObject]@{
            X = [double]$w.BoundingRect.X
            Y = [double]$w.BoundingRect.Y
            H = [double]$w.BoundingRect.Height
            T = $w.Text
        }
    }
}
$words = $words | Sort-Object Y, X
$rows = @()
foreach ($w in $words) {
    $placed = $false
    foreach ($row in $rows) {
        $tol = [Math]::Max(10.0, $row.H * 0.6)
        if ([Math]::Abs($w.Y - $row.Y) -le $tol) {
            $row.Items += $w
            $placed = $true
            break
        }
    }
    if (-not $placed) {
        $rows += [PSCustomObject]@{ Y = $w.Y; H = $w.H; Items = @($w) }
    }
}
foreach ($row in $rows) {
    $sorted = $row.Items | Sort-Object X
    $text = ($sorted | ForEach-Object { $_.T }) -join ' '
    Write-Output $text
}
"""


_BEV_STATION_RE = re.compile(
    r"\b(?:beverages?|drinks?|mocktails?|cocktails?|juices?|coffees?|teas?|chai|lassi|"
    r"milk\s*shakes?|shakes?|mojitos?|sodas?|aerated|buttermilk|chass|thandai|"
    r"coolers?|smoothies?|espresso|cappuccino|latte|hot\s+chocolate|"
    r"bottled\s+(?:drinking\s+)?water|mineral\s+water)\b",
    re.IGNORECASE,
)
_DESSERT_STATION_RE = re.compile(
    r"\b(?:desserts?|sweets|ice\s+creams?|kulfi|gulab\s+jamun|shrikhand|basundi|"
    r"aamras|rasmalai|jalebi|halwa|barfi|laddu|ladoo|brownies?|pastries|pastry|"
    r"tiramisu|cheesecake|pudding|mousse|custard|falooda|rabri|payasam|kheer|mithai)\b",
    re.IGNORECASE,
)
_BAKE_STATION_RE = re.compile(
    r"\b(?:bakery|breads?|buns?|croissants?|muffins?|cakes?|cupcakes?|pizzas?|"
    r"burgers?|sandwich(?:es)?|toast(?:s)?|bruschetta|garlic\s+bread|pastas?|puffs?|tarts?)\b",
    re.IGNORECASE,
)


_SAVORY_MEAL_OVERRIDE_RE = re.compile(
    r"\b(?:puri|bhaji|roti|paratha|naan|kulcha|rice|pulao|khichdi|biryani|dosa|idli|vada|uttapam|soup|chaat|tikka|sabzi|dal|kadhi)\b",
    re.IGNORECASE,
)


def infer_station_code(category_name: str, dish_name: str) -> str:
    clean_cat = "" if (category_name or "").strip().casefold() == "unclassified items" else (category_name or "")
    combined = f"{clean_cat} {dish_name}".strip()
    if _BEV_STATION_RE.search(combined):
        return "BEV"
    if _DESSERT_STATION_RE.search(combined) and not (
        clean_cat.strip().casefold() in {"meals", "thali", "main course", "lunch", "dinner"}
        or _SAVORY_MEAL_OVERRIDE_RE.search(dish_name or "")
    ):
        return "DESSERT"
    if _BAKE_STATION_RE.search(combined):
        return "BAKE"
    return "MAIN"


def generate_unique_menu_code(
    preferred_code: Optional[str],
    existing_codes: set[str],
    seq_start: int = 1,
) -> Tuple[str, int]:
    """Return a unique <=30-char uppercase menu item code, using PDF-XXX sequence if needed."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", (preferred_code or "").strip().upper())[:30]
    if cleaned and cleaned not in existing_codes:
        existing_codes.add(cleaned)
        return cleaned, seq_start
    seq = max(1, seq_start)
    while True:
        candidate = f"PDF-{seq:03d}"
        seq += 1
        if candidate not in existing_codes:
            existing_codes.add(candidate)
            return candidate, seq


def resolve_kitchen_station(
    preferred_station_id: Optional[str],
    default_station,
    category_name: str,
    dish_name: str,
    stations: list,
    station_by_code: dict,
):
    """Resolve an existing active KitchenStation without inventing station records from PDF text."""
    if preferred_station_id:
        match = next((s for s in stations if s.id == preferred_station_id), None)
        if match:
            return match
    if default_station is not None:
        return default_station
    inferred_code = infer_station_code(category_name, dish_name)
    return station_by_code.get(inferred_code) or station_by_code.get("MAIN") or stations[0]


def _price_to_paise(raw_price: str) -> int:
    try:
        return int(round(float(raw_price.replace(",", "")) * 100))
    except (AttributeError, TypeError, ValueError):
        return 0


def _has_dish_text(value: str) -> bool:
    """Reject price fragments such as ``100 /`` as menu item names."""
    return len(re.findall(r"[^\W\d_]", value, flags=re.UNICODE)) >= 3


def _looks_like_description(value: str) -> bool:
    """Recognize prose descriptions that appear between a title and price."""
    text = re.sub(r"\s+", " ", value).strip().casefold()
    if re.match(r"^(?:a|an|the)\s+", text):
        return True
    words = re.findall(r"[a-z]+", text)
    return len(words) >= 9 and any(
        phrase in text
        for phrase in (" served ", " prepared ", " combination of ", " cooked ", " made with ", " gravy")
    )


def _is_price_column_heading(value: str) -> bool:
    text = re.sub(r"[^a-z]+", " ", value.casefold()).strip()
    return text in {"dish price", "beverage price", "soup accompaniments price", "item price"}


def parse_menu_pdf_text(raw_text: str) -> List[Tuple[str, str, int, bool]]:
    """Extract menu items from title, description, and price table layouts."""
    parsed: List[Tuple[str, str, int, bool]] = []
    current_category = "Main Menu"
    pending_heading: Optional[str] = None
    pending_dish: Optional[str] = None

    def add_item(name: str, price_paise: int) -> None:
        clean_name = re.sub(
            r"\s*[\[(]\s*(veg|non[\s-]*veg)\s*[\])]", "", name, flags=re.IGNORECASE
        ).strip()
        if not clean_name or not _has_dish_text(clean_name) or price_paise <= 0:
            return
        is_veg = not bool(_NON_VEG_RE.search(f"{current_category} {clean_name}"))
        parsed.append((current_category, clean_name, price_paise, is_veg))

    for raw_line in (raw_text or "").splitlines():
        segments = [
            re.sub(r"\s+", " ", seg).strip()
            for seg in re.split(r"\s{6,}|\t{2,}", raw_line)
            if seg.strip()
        ]
        for line in segments:
            if len(line) < 2 or _NOISE_LINE_RE.match(line) or _is_price_column_heading(line):
                continue
            if re.fullmatch(r"[-\u2013\u2014=_*.\s]+", line):
                continue

            standalone = _STANDALONE_PRICE_RE.match(line)
            if standalone and (pending_dish or pending_heading):
                title = pending_dish or pending_heading
                if pending_heading and pending_dish:
                    current_category = pending_heading
                add_item(title, _price_to_paise(standalone.group("price")))
                pending_dish = None
                pending_heading = None
                continue

            match = _PRICE_LINE_RE.match(line)
            if match:
                raw_name = match.group("name").strip(" -\u2013\u2014\u00b7.:\t")
                if _looks_like_description(raw_name):
                    if pending_dish:
                        raw_name = pending_dish
                        pending_dish = None
                    elif pending_heading:
                        raw_name = pending_heading
                        pending_heading = None
                    else:
                        continue
                elif pending_dish and not _has_dish_text(raw_name):
                    raw_name = pending_dish
                    pending_dish = None
                else:
                    pending_dish = None

                if pending_heading:
                    current_category = pending_heading
                    pending_heading = None
                add_item(raw_name, _price_to_paise(match.group("price")))
                continue

            clean_heading = re.sub(
                r"^(category\s*:|[-\u2013\u2014*#]+\s*)|(\s*[-\u2013\u2014*#]+)$",
                "", line, flags=re.IGNORECASE,
            ).strip()
            if not 2 <= len(clean_heading) <= 80 or re.fullmatch(r"[\d\s/.,-]+", clean_heading):
                continue
            if _is_price_column_heading(clean_heading):
                continue

            if _looks_like_description(clean_heading):
                # The preceding unpriced line is the item title; this line is
                # its description and should never become a category or dish.
                if pending_heading:
                    pending_dish = pending_heading
                    pending_heading = None
                continue

            # Titles with variant lists commonly have their price on a later
            # line. Keep them pending while leaving the current section intact.
            if "(" in clean_heading or "/" in clean_heading:
                pending_dish = clean_heading
                continue
            if pending_dish:
                if not _has_dish_text(clean_heading):
                    continue
                pending_dish = None
            if pending_heading:
                current_category = pending_heading
            pending_heading = clean_heading.title() if clean_heading.isupper() else clean_heading

    return parsed

def extract_text_via_ocr(raw_bytes: bytes) -> str:
    """Render PDF pages with pypdfium2 and extract text via Windows built-in OCR."""
    if pdfium is None or os.name != "nt":
        return ""

    doc = pdfium.PdfDocument(raw_bytes)
    all_lines: List[str] = []

    with tempfile.NamedTemporaryFile(suffix=".ps1", mode="w", delete=False, encoding="utf-8") as psf:
        psf.write(_WIN_OCR_PS1)
        ps_path = psf.name

    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            pil_img = page.render(scale=2.5).to_pil()
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                pil_img.save(tf.name)
                img_path = tf.name
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path, "-ImgPath", img_path],
                    capture_output=True,
                    timeout=30,
                )
                # Windows PowerShell may emit using the active console code
                # page (often Windows-1252), even when the script is UTF-8.
                # Decode lossily so OCR text can still be parsed instead of
                # raising UnicodeDecodeError while subprocess reads stdout.
                stdout = proc.stdout or b""
                if isinstance(stdout, bytes):
                    try:
                        decoded_stdout = stdout.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        decoded_stdout = stdout.decode("cp1252", errors="replace")
                else:
                    decoded_stdout = str(stdout)
                if proc.returncode == 0 and decoded_stdout.strip():
                    all_lines.append(decoded_stdout.strip())
            finally:
                if os.path.exists(img_path):
                    os.unlink(img_path)
    finally:
        doc.close()
        if os.path.exists(ps_path):
            os.unlink(ps_path)

    return "\n".join(all_lines)


def extract_text_via_pdfium(raw_bytes: bytes) -> str:
    """Extract the PDF text layer with PDFium as an independent fallback."""
    if pdfium is None:
        return ""
    doc = None
    pages: List[str] = []
    try:
        doc = pdfium.PdfDocument(raw_bytes)
        for index in range(len(doc)):
            page = doc[index]
            text_page = None
            try:
                text_page = page.get_textpage()
                pages.append(text_page.get_text_range() or "")
            finally:
                if text_page is not None:
                    text_page.close()
                page.close()
    except Exception:
        return ""
    finally:
        if doc is not None:
            doc.close()
    return "\n".join(pages)


def _candidate_score(items: List[Tuple[str, str, int, bool]]) -> int:
    score = len(items)
    for category, _name, _price, _is_veg in items:
        # A variant-like category suggests this source split a dish title into
        # the wrong table column.
        if "(" in category or "/" in category:
            score -= 2
    return score


def extract_menu_items_from_pdf(raw_bytes: bytes) -> List[Tuple[str, str, int, bool]]:
    """Extract menu items using the hybrid layout-aware PDF extraction pipeline."""
    from backend.app.services.menu_import.pipeline import extract_menu_from_pdf_bytes

    result = extract_menu_from_pdf_bytes(raw_bytes)
    extracted: List[Tuple[str, str, int, bool]] = []
    for cat in result.categories:
        for item in cat.items:
            if item.price_paise is not None and item.price_paise > 0:
                extracted.append(
                    (
                        cat.name,
                        item.name,
                        item.price_paise,
                        True if item.is_veg is None else bool(item.is_veg),
                    )
                )
    return extracted
