import os
import re
import shutil
import subprocess
import tempfile
from typing import List, Optional, Tuple

import cv2
import fitz
import numpy as np
import pytesseract

from backend.app.config import settings
from backend.app.services.menu_import.models import TextLine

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

foreach ($line in $result.Lines) {
    foreach ($w in $line.Words) {
        $x = [Math]::Round([double]$w.BoundingRect.X, 1)
        $y = [Math]::Round([double]$w.BoundingRect.Y, 1)
        $wd = [Math]::Round([double]$w.BoundingRect.Width, 1)
        $ht = [Math]::Round([double]$w.BoundingRect.Height, 1)
        Write-Output "$x`t$y`t$wd`t$ht`t$($w.Text)"
    }
}
"""


def _find_tesseract_cmd() -> Optional[str]:
    if settings.TESSERACT_CMD and os.path.isfile(settings.TESSERACT_CMD):
        return settings.TESSERACT_CMD
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe"),
    ):
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def preprocess_image_for_ocr(bgr_image: np.ndarray) -> np.ndarray:
    """Apply OpenCV grayscale, upscale, denoise, CLAHE contrast, and deskewing."""
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)

    # Upscale low-res renders so small menu fonts are legible
    h, w = gray.shape[:2]
    if w < 1400:
        scale = 1400.0 / max(1, w)
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    # Gentle denoising while preserving text edges
    denoised = cv2.bilateralFilter(gray, 5, 45, 45)

    # Contrast improvement (CLAHE)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(denoised)

    # Deskew if skewed between 0.4 and 15 degrees
    _, thresh = cv2.threshold(enhanced, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) > 100:
        rect = cv2.minAreaRect(coords)
        angle = rect[-1]
        if angle < -45:
            angle = -(90 + angle)
        else:
            angle = -angle
        if 0.4 < abs(angle) < 15.0:
            (ch, cw) = enhanced.shape[:2]
            center = (cw // 2, ch // 2)
            m = cv2.getRotationMatrix2D(center, angle, 1.0)
            enhanced = cv2.warpAffine(
                enhanced, m, (cw, ch), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
            )

    return enhanced


def _group_words_to_lines(
    words: List[Tuple[float, float, float, float, str, float]],
    page_number: int,
    scale_x: float,
    scale_y: float,
) -> Tuple[List[TextLine], Optional[float]]:
    if not words:
        return [], None

    # Sort top-to-bottom, left-to-right
    words_sorted = sorted(words, key=lambda w: (w[1], w[0]))
    rows: List[List[Tuple[float, float, float, float, str, float]]] = []

    for w in words_sorted:
        wx, wy, ww, wh, wt, wc = w
        placed = False
        for row in rows:
            ref_y = row[0][1]
            ref_h = max(row[0][3], wh)
            if abs(wy - ref_y) <= max(8.0, ref_h * 0.55):
                row.append(w)
                placed = True
                break
        if not placed:
            rows.append([w])

    lines: List[TextLine] = []
    all_confs: List[float] = []

    for row in rows:
        row.sort(key=lambda item: item[0])
        # Split row into separate segments if there is a wide horizontal gap (> 3.5x avg height)
        avg_h = sum(item[3] for item in row) / len(row)
        gap_threshold = max(40.0, avg_h * 2.5)
        segments: List[List[Tuple[float, float, float, float, str, float]]] = [[row[0]]]
        for item in row[1:]:
            prev = segments[-1][-1]
            gap = item[0] - (prev[0] + prev[2])
            if gap > gap_threshold:
                segments.append([item])
            else:
                segments[-1].append(item)

        for seg in segments:
            text = re.sub(r"\s+", " ", " ".join(s[4] for s in seg)).strip()
            if not text:
                continue
            x0 = min(s[0] for s in seg) * scale_x
            y0 = min(s[1] for s in seg) * scale_y
            x1 = max(s[0] + s[2] for s in seg) * scale_x
            y1 = max(s[1] + s[3] for s in seg) * scale_y
            confs = [s[5] for s in seg if s[5] >= 0]
            mean_conf = (sum(confs) / len(confs)) if confs else 0.75
            all_confs.append(mean_conf)
            est_font_size = max(8.0, (y1 - y0) * 0.85)
            lines.append(
                TextLine(
                    text=text,
                    page_number=page_number,
                    x0=round(x0, 2),
                    y0=round(y0, 2),
                    x1=round(x1, 2),
                    y1=round(y1, 2),
                    font_size=round(est_font_size, 2),
                    is_bold=False,
                    is_italic=False,
                    font_name="ocr",
                    source="ocr",
                    ocr_confidence=round(mean_conf, 3),
                )
            )

    page_conf = round(sum(all_confs) / len(all_confs), 3) if all_confs else None
    return lines, page_conf


def _run_tesseract_ocr(
    processed_img: np.ndarray,
    ocr_languages: str,
) -> List[Tuple[float, float, float, float, str, float]]:
    tesseract_cmd = _find_tesseract_cmd()
    if not tesseract_cmd:
        raise RuntimeError("Tesseract binary not found")
    pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
    data = pytesseract.image_to_data(
        processed_img,
        lang=ocr_languages or "eng",
        config="--psm 6",
        output_type=pytesseract.Output.DICT,
    )
    words: List[Tuple[float, float, float, float, str, float]] = []
    n = len(data.get("text", []))
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        raw_conf = float(data["conf"][i])
        conf = max(0.0, min(1.0, raw_conf / 100.0)) if raw_conf >= 0 else 0.65
        words.append(
            (
                float(data["left"][i]),
                float(data["top"][i]),
                float(data["width"][i]),
                float(data["height"][i]),
                txt,
                conf,
            )
        )
    return words


def _run_windows_ocr(
    processed_img: np.ndarray,
) -> List[Tuple[float, float, float, float, str, float]]:
    if os.name != "nt":
        raise RuntimeError("Windows OCR is only available on Windows")

    with tempfile.NamedTemporaryFile(suffix=".ps1", mode="w", delete=False, encoding="utf-8") as psf:
        psf.write(_WIN_OCR_PS1)
        ps_path = psf.name
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        img_path = tf.name

    try:
        cv2.imwrite(img_path, processed_img)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path, "-ImgPath", img_path],
            capture_output=True,
            timeout=30,
        )
        stdout = proc.stdout or b""
        try:
            decoded = stdout.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = stdout.decode("cp1252", errors="replace")

        if proc.returncode != 0:
            raise RuntimeError(f"Windows OCR failed with exit code {proc.returncode}")

        words: List[Tuple[float, float, float, float, str, float]] = []
        for line in decoded.splitlines():
            parts = line.split("\t", 4)
            if len(parts) != 5:
                continue
            try:
                x, y, w, h = float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
                txt = parts[4].strip()
                if txt:
                    words.append((x, y, w, h, txt, 0.80))
            except ValueError:
                continue
        return words
    finally:
        if os.path.exists(img_path):
            os.unlink(img_path)
        if os.path.exists(ps_path):
            os.unlink(ps_path)


def extract_ocr_page(
    fitz_page: fitz.Page,
    page_number: int,
    ocr_languages: str = "eng",
) -> Tuple[List[TextLine], Optional[float]]:
    """Render PDF page with PyMuPDF, preprocess with OpenCV, and run local OCR."""
    pix = fitz_page.get_pixmap(dpi=220, alpha=False)
    img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 3:
        bgr = cv2.cvtColor(img_arr, cv2.COLOR_RGB2BGR)
    elif pix.n == 4:
        bgr = cv2.cvtColor(img_arr, cv2.COLOR_RGBA2BGR)
    else:
        bgr = cv2.cvtColor(img_arr, cv2.COLOR_GRAY2BGR)

    processed = preprocess_image_for_ocr(bgr)
    proc_h, proc_w = processed.shape[:2]
    scale_x = float(fitz_page.rect.width) / max(1, proc_w)
    scale_y = float(fitz_page.rect.height) / max(1, proc_h)

    words: List[Tuple[float, float, float, float, str, float]] = []
    tesseract_cmd = _find_tesseract_cmd()
    if tesseract_cmd:
        words = _run_tesseract_ocr(processed, ocr_languages=ocr_languages)
    else:
        words = _run_windows_ocr(processed)

    return _group_words_to_lines(words, page_number=page_number, scale_x=scale_x, scale_y=scale_y)
