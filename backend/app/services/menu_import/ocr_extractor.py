import atexit
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
from typing import List, Optional, Tuple

import cv2
import fitz
import numpy as np
import pytesseract

from backend.app.config import settings
from backend.app.services.menu_import.models import PRICE_ONLY_RE as _PRICE_ONLY_RE, TextLine

_WIN_OCR_WORKER_PS1 = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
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

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    Write-Output "__NO_ENGINE__"
    [Console]::Out.Flush()
    exit 2
}
Write-Output "__READY__"
[Console]::Out.Flush()

while ($null -ne ($imgPath = [Console]::In.ReadLine())) {
    if ($imgPath -eq "__EXIT__") { break }
    if ([string]::IsNullOrWhiteSpace($imgPath)) { continue }
    try {
        $fs = [System.IO.File]::OpenRead($imgPath)
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $bitmap.Dispose()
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
    } catch {
        Write-Output "__OCR_ERR__`t$($_.Exception.Message)"
    }
    Write-Output "__OCR_DONE__"
    [Console]::Out.Flush()
}
"""


class _PersistentWinOcrWorker:
    """Persistent warm PowerShell WinRT OCR worker avoiding per-page CLR startup overhead."""

    def __init__(self, script_path: str):
        self.script_path = script_path
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8-sig",
        )
        ready = self._readline_with_timeout(25.0)
        if ready != "__READY__":
            self.close()
            raise RuntimeError(f"Windows OCR worker failed to initialize ({ready!r})")

    def _readline_with_timeout(self, timeout_s: float) -> Optional[str]:
        result: List[Optional[str]] = [None]

        def _reader():
            try:
                result[0] = self.proc.stdout.readline() if self.proc.stdout else ""
            except Exception:
                result[0] = ""

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout_s)
        if t.is_alive():
            raise TimeoutError("Windows OCR worker timed out")
        return result[0].rstrip("\r\n") if result[0] is not None else None

    def recognize(self, img_path: str, timeout_s: float = 45.0) -> List[Tuple[float, float, float, float, str, float]]:
        if self.proc.poll() is not None or not self.proc.stdin:
            raise RuntimeError("Windows OCR worker process exited unexpectedly")
        self.proc.stdin.write(img_path + "\n")
        self.proc.stdin.flush()

        words: List[Tuple[float, float, float, float, str, float]] = []
        err_msg: Optional[str] = None
        while True:
            line = self._readline_with_timeout(timeout_s)
            if line is None or line == "":
                if self.proc.poll() is not None:
                    raise RuntimeError("Windows OCR worker terminated mid-page")
                continue
            if line == "__OCR_DONE__":
                break
            if line.startswith("__OCR_ERR__\t"):
                err_msg = line.split("\t", 1)[1]
                continue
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

        if err_msg:
            raise RuntimeError(f"Windows OCR error: {err_msg}")
        return words

    def close(self) -> None:
        try:
            if self.proc.poll() is None and self.proc.stdin:
                try:
                    self.proc.stdin.write("__EXIT__\n")
                    self.proc.stdin.flush()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=2.0)
                except Exception:
                    self.proc.kill()
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


class _WinOcrPool:
    """Thread-safe bounded pool of persistent Windows OCR workers."""

    def __init__(self, max_workers: int = 2):
        self.max_workers = max(1, min(4, max_workers))
        self._lock = threading.Lock()
        self._idle: queue.LifoQueue[_PersistentWinOcrWorker] = queue.LifoQueue()
        self._all_workers: List[_PersistentWinOcrWorker] = []
        self._script_path: Optional[str] = None

    def _ensure_script(self) -> str:
        with self._lock:
            if self._script_path and os.path.isfile(self._script_path):
                return self._script_path
            with tempfile.NamedTemporaryFile(
                suffix=".ps1", prefix="atithya_winocr_", mode="w", delete=False, encoding="utf-8"
            ) as psf:
                psf.write(_WIN_OCR_WORKER_PS1)
                self._script_path = psf.name
            return self._script_path

    def recognize(self, img_path: str) -> List[Tuple[float, float, float, float, str, float]]:
        script_path = self._ensure_script()
        worker: Optional[_PersistentWinOcrWorker] = None
        try:
            try:
                worker = self._idle.get_nowait()
                if worker.proc.poll() is not None:
                    worker.close()
                    worker = None
            except queue.Empty:
                worker = None

            if worker is None:
                worker = _PersistentWinOcrWorker(script_path)
                with self._lock:
                    self._all_workers.append(worker)

            words = worker.recognize(img_path)
            self._idle.put(worker)
            worker = None
            return words
        finally:
            if worker is not None:
                worker.close()

    def shutdown(self) -> None:
        with self._lock:
            workers = list(self._all_workers)
            self._all_workers.clear()
            spath = self._script_path
            self._script_path = None
        while not self._idle.empty():
            try:
                self._idle.get_nowait()
            except queue.Empty:
                break
        for w in workers:
            w.close()
        if spath and os.path.exists(spath):
            try:
                os.unlink(spath)
            except Exception:
                pass


_WIN_OCR_POOL = _WinOcrPool(max_workers=settings.MENU_IMPORT_OCR_WORKERS)
atexit.register(_WIN_OCR_POOL.shutdown)


_TESSERACT_CMD_CACHE: Optional[str] = None
_TESSERACT_CHECKED = False


def _find_tesseract_cmd() -> Optional[str]:
    global _TESSERACT_CMD_CACHE, _TESSERACT_CHECKED
    if _TESSERACT_CHECKED:
        return _TESSERACT_CMD_CACHE
    if settings.TESSERACT_CMD and os.path.isfile(settings.TESSERACT_CMD):
        _TESSERACT_CMD_CACHE = settings.TESSERACT_CMD
        _TESSERACT_CHECKED = True
        return _TESSERACT_CMD_CACHE
    found = shutil.which("tesseract")
    if found:
        _TESSERACT_CMD_CACHE = found
        _TESSERACT_CHECKED = True
        return _TESSERACT_CMD_CACHE
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe"),
    ):
        if candidate and os.path.isfile(candidate):
            _TESSERACT_CMD_CACHE = candidate
            _TESSERACT_CHECKED = True
            return _TESSERACT_CMD_CACHE
    _TESSERACT_CHECKED = True
    return None


def _needs_heavy_denoise(gray: np.ndarray) -> bool:
    """Fast heuristic check for low-contrast or camera-speckle scans requiring bilateral+CLAHE."""
    h, w = gray.shape[:2]
    step_y = max(1, h // 180)
    step_x = max(1, w // 180)
    sample = gray[::step_y, ::step_x]
    p10, p90 = np.percentile(sample, (10, 90))
    if (p90 - p10) < 135 or p90 < 210:
        return True
    # Background speckle check on predominantly light background pixels
    bright = sample[sample >= 180]
    if bright.size > 50 and float(np.std(bright)) > 11.0:
        return True
    return False


def preprocess_image_for_ocr(bgr_image: np.ndarray, high_quality: bool = False) -> np.ndarray:
    """Adaptive OpenCV grayscale, scale normalization, noise-aware enhancement, and fast deskewing."""
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)

    # Upscale only genuinely small renders so tiny menu fonts stay legible
    h, w = gray.shape[:2]
    if w < 1350:
        scale = 1400.0 / max(1, w)
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        h, w = gray.shape[:2]

    if high_quality or _needs_heavy_denoise(gray):
        denoised = cv2.bilateralFilter(gray, 5, 45, 45)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        enhanced = clahe.apply(denoised)
    else:
        # Clean high-contrast scans do not need expensive bilateral smoothing; mild sharpen/normalize only
        enhanced = gray

    # Compute deskew angle on a downscaled proxy (~800px wide) for 4x contour speedup
    ds_scale = min(1.0, 800.0 / max(1, w))
    if ds_scale < 0.9:
        small = cv2.resize(enhanced, (max(1, int(w * ds_scale)), max(1, int(h * ds_scale))), interpolation=cv2.INTER_AREA)
    else:
        small = enhanced

    _, thresh = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    kw = max(12, int(round(35 * ds_scale)))
    line_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 3))
    dilated = cv2.dilate(thresh, line_kernel, iterations=1)
    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_long = max(24.0, 60.0 * ds_scale)
    line_angles: List[float] = []
    for cnt in contours:
        rect = cv2.minAreaRect(cnt)
        rw, rh = rect[1]
        if rw < 1 or rh < 1:
            continue
        long_side, short_side = max(rw, rh), min(rw, rh)
        if long_side / short_side < 3.0 or long_side < min_long:
            continue
        ang = rect[-1]
        if rw < rh:
            ang = ang - 90.0
        if ang < -45.0:
            ang += 90.0
        elif ang > 45.0:
            ang -= 90.0
        line_angles.append(-ang)
    if len(line_angles) >= 3:
        line_angles.sort()
        med_angle = line_angles[len(line_angles) // 2]
        spread = sum(1 for a in line_angles if abs(a - med_angle) <= 2.0)
        if spread >= max(3, len(line_angles) // 2) and 0.4 < abs(med_angle) < 12.0:
            center = (w // 2, h // 2)
            m = cv2.getRotationMatrix2D(center, med_angle, 1.0)
            enhanced = cv2.warpAffine(
                enhanced, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
            )

    return enhanced


def _group_words_to_lines(
    words: List[Tuple[float, float, float, float, str, float]],
    page_number: int,
    scale_x: float,
    scale_y: float,
    processed_img: Optional[np.ndarray] = None,
) -> Tuple[List[TextLine], Optional[float]]:
    if not words:
        return [], None

    # Sort top-to-bottom by vertical center, then left-to-right
    words_sorted = sorted(words, key=lambda w: (w[1] + w[3] / 2.0, w[0]))
    rows: List[List[Tuple[float, float, float, float, str, float]]] = []

    for w in words_sorted:
        wx, wy, ww, wh, wt, wc = w
        w_yc = wy + wh / 2.0
        placed = False
        for row in rows:
            ref_yc = sum(item[1] + item[3] / 2.0 for item in row) / len(row)
            ref_h = sum(item[3] for item in row) / len(row)
            if abs(w_yc - ref_yc) <= max(8.0, min(ref_h, wh) * 0.65):
                row.append(w)
                placed = True
                break
        if not placed:
            rows.append([w])

    lines: List[TextLine] = []
    all_confs: List[float] = []
    stroke_metrics: List[Optional[Tuple[float, float]]] = []  # (p75_stroke_r, ratio)

    page_bw: Optional[np.ndarray] = None
    page_dist: Optional[np.ndarray] = None
    if processed_img is not None and len(rows) >= 3:
        try:
            _, page_bw = cv2.threshold(processed_img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
            page_dist = cv2.distanceTransform(page_bw, cv2.DIST_L2, 3)
        except Exception:
            page_bw = None
            page_dist = None

    for row in rows:
        row.sort(key=lambda item: item[0])
        # Split row into separate segments if there is a wide horizontal gap
        avg_h = sum(item[3] for item in row) / len(row)
        gap_threshold = max(28.0, avg_h * 1.75)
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
            px0 = min(s[0] for s in seg)
            py0 = min(s[1] for s in seg)
            px1 = max(s[0] + s[2] for s in seg)
            py1 = max(s[1] + s[3] for s in seg)
            x0 = px0 * scale_x
            y0 = py0 * scale_y
            x1 = px1 * scale_x
            y1 = py1 * scale_y
            confs = [s[5] for s in seg if s[5] >= 0]
            mean_conf = (sum(confs) / len(confs)) if confs else 0.75
            all_confs.append(mean_conf)
            est_font_size = max(8.0, (y1 - y0) * 0.85)

            s_metric: Optional[Tuple[float, float]] = None
            if processed_img is not None and len(text) >= 2:
                try:
                    ih, iw = processed_img.shape[:2]
                    cx0 = max(0, int(px0) - 2)
                    cy0 = max(0, int(py0) - 2)
                    cx1 = min(iw, int(px1) + 2)
                    cy1 = min(ih, int(py1) + 2)
                    crop_area = max(1, (cx1 - cx0) * (cy1 - cy0))
                    if cx1 > cx0 + 4 and cy1 > cy0 + 4:
                        bw = None
                        dist = None
                        if page_bw is not None and page_dist is not None:
                            bw = page_bw[cy0:cy1, cx0:cx1]
                            fg_c = int(np.count_nonzero(bw))
                            if 12 <= fg_c <= int(crop_area * 0.85):
                                dist = page_dist[cy0:cy1, cx0:cx1]
                            else:
                                bw = None
                        if bw is None or dist is None:
                            crop = processed_img[cy0:cy1, cx0:cx1]
                            _, bw = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
                            if int(np.count_nonzero(bw)) >= 12:
                                dist = cv2.distanceTransform(bw, cv2.DIST_L2, 3)
                        if bw is not None and dist is not None:
                            vals = dist[bw > 0]
                            if vals.size >= 12:
                                ys = np.where(bw > 0)[0]
                                tight_h = max(1, int(ys.max() - ys.min() + 1))
                                p75 = float(np.percentile(vals, 75))
                                s_metric = (p75, p75 / tight_h)
                except Exception:
                    s_metric = None
            stroke_metrics.append(s_metric)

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

    # Mark OCR lines as bold only when both absolute stroke radius and normalized
    # stroke-to-height ratio are significantly thicker than the page median.
    valid_metrics = [m for m in stroke_metrics if m is not None]
    if len(valid_metrics) >= 3:
        p75_vals = sorted(m[0] for m in valid_metrics)
        ratio_vals = sorted(m[1] for m in valid_metrics)
        med_p75 = p75_vals[len(p75_vals) // 2]
        med_ratio = ratio_vals[len(ratio_vals) // 2]
        if med_p75 > 0 and med_ratio > 0:
            for ln, metric in zip(lines, stroke_metrics):
                if metric is not None and metric[0] >= med_p75 * 1.35 and metric[1] >= med_ratio * 1.32:
                    ln.is_bold = True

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

    with tempfile.NamedTemporaryFile(suffix=".bmp", prefix="atithya_ocr_", delete=False) as tf:
        img_path = tf.name

    try:
        cv2.imwrite(img_path, processed_img)
        return _WIN_OCR_POOL.recognize(img_path)
    finally:
        if os.path.exists(img_path):
            try:
                os.unlink(img_path)
            except Exception:
                pass


def _compute_adaptive_ocr_dpi(fitz_page: fitz.Page) -> float:
    """
    Pick an adaptive render DPI aiming for ~1550px width (fast & legible on Pass 1,
    while orphan-price retry upgrades specific pages cleanly).
    """
    page_w = max(1.0, float(fitz_page.rect.width))
    page_h = max(1.0, float(fitz_page.rect.height))
    target_dpi = (1550.0 * 72.0) / page_w
    max_edge_dpi = (2400.0 * 72.0) / max(page_w, page_h)
    dpi = min(target_dpi, max_edge_dpi)
    min_width_dpi = (1350.0 * 72.0) / page_w
    return max(min(220.0, min_width_dpi), min(220.0, max(105.0, dpi)))


def _count_orphan_right_prices_with_ink(
    lines: List[TextLine],
    processed_img: Optional[np.ndarray],
    scale_x: float,
    scale_y: float,
    page_w: float,
) -> int:
    """Count standalone right-aligned prices lacking a left-side dish line despite visible ink."""
    if not lines or processed_img is None or scale_x <= 0 or scale_y <= 0:
        return 0
    orphans = 0
    for ln in lines:
        if ln.x0 < page_w * 0.55 or not _PRICE_ONLY_RE.match(ln.text.strip()):
            continue
        has_left_neighbor = any(
            other is not ln
            and other.x0 < ln.x0 - 25.0
            and abs(other.y_center - ln.y_center) <= max(7.0, ln.height * 0.75)
            for other in lines
        )
        if has_left_neighbor:
            continue
        y0_px = max(0, int(ln.y0 / scale_y) - 2)
        y1_px = min(processed_img.shape[0], int(ln.y1 / scale_y) + 2)
        x1_px = max(1, int((ln.x0 - 20.0) / scale_x))
        x0_px = max(0, int((page_w * 0.08) / scale_x))
        if y1_px > y0_px and x1_px > x0_px + 20:
            band = processed_img[y0_px:y1_px, x0_px:x1_px]
            if float(np.mean(band < 180)) > 0.004:
                orphans += 1
    return orphans


def _run_ocr_render_and_recognize(
    fitz_page: fitz.Page,
    page_number: int,
    ocr_languages: str,
    dpi: float,
    high_quality: bool,
) -> Tuple[List[TextLine], Optional[float], float]:
    pix = fitz_page.get_pixmap(dpi=int(round(dpi)), alpha=False)
    img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 3:
        bgr = cv2.cvtColor(img_arr, cv2.COLOR_RGB2BGR)
    elif pix.n == 4:
        bgr = cv2.cvtColor(img_arr, cv2.COLOR_RGBA2BGR)
    else:
        bgr = cv2.cvtColor(img_arr, cv2.COLOR_GRAY2BGR)

    processed = preprocess_image_for_ocr(bgr, high_quality=high_quality)
    proc_h, proc_w = processed.shape[:2]
    scale_x = float(fitz_page.rect.width) / max(1, proc_w)
    scale_y = float(fitz_page.rect.height) / max(1, proc_h)

    # Estimate whether page has visible ink on a coarse stride before trusting empty OCR
    ink_ratio = float(np.mean(processed[::4, ::4] < 180))

    if _find_tesseract_cmd():
        words = _run_tesseract_ocr(processed, ocr_languages=ocr_languages)
    else:
        words = _run_windows_ocr(processed)

    lines, page_conf = _group_words_to_lines(
        words,
        page_number=page_number,
        scale_x=scale_x,
        scale_y=scale_y,
        processed_img=processed,
    )
    orphans = _count_orphan_right_prices_with_ink(
        lines, processed, scale_x, scale_y, float(fitz_page.rect.width)
    )
    if orphans > 0:
        # Encode orphan presence above 1.0 cleanly in ink_ratio return without changing helper signature
        ink_ratio = 1.0 + float(orphans)
    return lines, page_conf, ink_ratio


def extract_ocr_page(
    fitz_page: fitz.Page,
    page_number: int,
    ocr_languages: str = "eng",
) -> Tuple[List[TextLine], Optional[float]]:
    """Render PDF page with adaptive DPI, preprocess with OpenCV, and retry only if quality is low."""
    base_dpi = _compute_adaptive_ocr_dpi(fitz_page)
    lines, page_conf, ink_ratio = _run_ocr_render_and_recognize(
        fitz_page,
        page_number=page_number,
        ocr_languages=ocr_languages,
        dpi=base_dpi,
        high_quality=False,
    )

    orphans1 = int(ink_ratio - 1.0) if ink_ratio > 1.0 else 0
    raw_ink = 0.05 if ink_ratio > 1.0 else ink_ratio
    char_cnt = sum(len(l.text.strip()) for l in lines)
    needs_quality_retry = (
        (char_cnt == 0 and raw_ink > 0.002)
        or (char_cnt < 15 and raw_ink > 0.004)
        or (page_conf is not None and page_conf < 0.58)
        or orphans1 > 0
    )
    if needs_quality_retry:
        retry_dpi = min(240.0, max(210.0, base_dpi * 1.28))
        lines2, conf2, ink2 = _run_ocr_render_and_recognize(
            fitz_page,
            page_number=page_number,
            ocr_languages=ocr_languages,
            dpi=retry_dpi,
            high_quality=True,
        )
        orphans2 = int(ink2 - 1.0) if ink2 > 1.0 else 0
        if orphans1 > 0 and orphans2 < orphans1:
            return lines2, conf2
        score1 = char_cnt * (page_conf or 0.5)
        char_cnt2 = sum(len(l.text.strip()) for l in lines2)
        score2 = char_cnt2 * (conf2 or 0.5)
        if orphans2 <= orphans1 and score2 > score1:
            return lines2, conf2

    return lines, page_conf
