from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import logging
import os
import threading
import time
from typing import Callable, Dict, List, Optional
import uuid

import fitz
from sqlalchemy.orm import Session, joinedload

from backend.app.config import settings
from backend.app.models.kitchen import KitchenStation
from backend.app.models.menu_import import (
    MenuImportCategory,
    MenuImportItem,
    MenuImportJob,
    MenuImportPage,
    MenuImportVariant,
)
from backend.app.models.restaurant import FoodCategory, MenuItem, MenuVariant
from backend.app.services.menu_pdf_parser import (
    generate_unique_menu_code,
    resolve_kitchen_station,
)
from backend.app.services.menu_import.digital_extractor import (
    extract_digital_page,
    open_pdfplumber_doc,
)
from backend.app.services.menu_import.duplicate_detector import (
    detect_duplicates,
    match_existing_catalog_records,
    normalize_menu_text,
)
from backend.app.services.menu_import import ocr_extractor as ocr_extractor_mod
from backend.app.services.menu_import.gemini_parser import (
    GeminiUnavailableError,
    is_gemini_enabled,
    parse_pdf_with_gemini,
)
from backend.app.services.menu_import.layout_analyzer import order_page_lines_by_layout
from backend.app.services.menu_import.menu_parser import parse_ordered_pages
from backend.app.services.menu_import.models import (
    ENDS_WITH_PRICE_RE as _ENDS_WITH_PRICE_RE,
    ExtractionResult,
    PageExtraction,
    TableRegion,
    TextLine,
)
from backend.app.services.menu_import.ocr_extractor import extract_ocr_page
from backend.app.services.menu_import.pdf_validator import PDFValidationError, validate_pdf_bytes


_PROGRESS_LOCK = threading.Lock()
_JOB_PROGRESS: Dict[str, dict] = {}
logger = logging.getLogger("atithya.menu_import")


def get_job_live_progress(job_id: str) -> Optional[dict]:
    with _PROGRESS_LOCK:
        snap = _JOB_PROGRESS.get(job_id)
        return dict(snap) if snap else None


def _set_job_progress(job_id: str, **updates) -> None:
    with _PROGRESS_LOCK:
        cur = _JOB_PROGRESS.get(job_id, {})
        cur.update(updates)
        _JOB_PROGRESS[job_id] = cur


def _estimate_page_items(page_res: PageExtraction) -> int:
    if page_res.extraction_status == "failed":
        return 0
    table_rows = sum(max(0, len(t.rows) - 1) for t in page_res.tables)
    line_hits = sum(1 for ln in page_res.lines if _ENDS_WITH_PRICE_RE.search(ln.text.strip()))
    return table_rows + line_hits


def _serialize_page_cache(
    pages: List[PageExtraction],
    parser_engine: Optional[str] = None,
    fallback_reason: Optional[str] = None,
) -> dict:
    payload: Dict[str, dict] = {}
    if parser_engine is not None or fallback_reason is not None:
        payload["__meta__"] = {
            "parser_engine": parser_engine or "hybrid_local",
            "fallback_reason": fallback_reason,
        }
    for p in pages:
        if p.extraction_status != "completed":
            continue
        payload[str(p.page_number)] = {
            "page_number": p.page_number,
            "width": p.width,
            "height": p.height,
            "extraction_method": p.extraction_method,
            "extraction_status": p.extraction_status,
            "ocr_confidence": p.ocr_confidence,
            "raw_text_length": p.raw_text_length,
            "lines": [
                {
                    "text": l.text,
                    "page_number": l.page_number,
                    "x0": l.x0,
                    "y0": l.y0,
                    "x1": l.x1,
                    "y1": l.y1,
                    "font_size": l.font_size,
                    "is_bold": l.is_bold,
                    "is_italic": l.is_italic,
                    "font_name": l.font_name,
                    "source": l.source,
                    "ocr_confidence": l.ocr_confidence,
                    "column_index": l.column_index,
                    "right_aligned_text": l.right_aligned_text,
                    "text_color": l.text_color,
                    "has_decoration": l.has_decoration,
                }
                for l in p.lines
            ],
            "tables": [
                {
                    "page_number": t.page_number,
                    "x0": t.x0,
                    "y0": t.y0,
                    "x1": t.x1,
                    "y1": t.y1,
                    "rows": t.rows,
                }
                for t in p.tables
            ],
            "gemini_page": p.gemini_page,
        }
    return payload


def _save_page_cache(
    cache_path: str,
    pages: List[PageExtraction],
    parser_engine: Optional[str] = None,
    fallback_reason: Optional[str] = None,
) -> None:
    try:
        with open(cache_path, "w", encoding="utf-8") as cf:
            json.dump(
                _serialize_page_cache(pages, parser_engine=parser_engine, fallback_reason=fallback_reason),
                cf,
            )
    except Exception:
        pass


def load_page_cache_meta(cache_path: str) -> dict:
    """Read parser engine metadata persisted alongside the cached pages JSON."""
    if not cache_path or not os.path.isfile(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as cf:
            raw = json.load(cf)
        if not isinstance(raw, dict):
            return {}
        meta = raw.get("__meta__")
        if isinstance(meta, dict) and meta.get("parser_engine"):
            return meta
        has_gemini = any(
            isinstance(v, dict) and v.get("gemini_page") is not None
            for k, v in raw.items()
            if str(k).isdigit()
        )
        return {"parser_engine": "gemini" if has_gemini else "local_ocr_fallback", "fallback_reason": None}
    except Exception:
        return {}


def _load_page_cache(cache_path: str) -> Dict[int, PageExtraction]:
    if not os.path.isfile(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as cf:
            raw = json.load(cf)
        out: Dict[int, PageExtraction] = {}
        for k, entry in (raw or {}).items():
            if not str(k).isdigit() or not isinstance(entry, dict):
                continue
            pnum = int(entry.get("page_number", k))
            lines = [
                TextLine(
                    text=ld["text"],
                    page_number=int(ld.get("page_number", pnum)),
                    x0=float(ld["x0"]),
                    y0=float(ld["y0"]),
                    x1=float(ld["x1"]),
                    y1=float(ld["y1"]),
                    font_size=float(ld.get("font_size", 11.0)),
                    is_bold=bool(ld.get("is_bold", False)),
                    is_italic=bool(ld.get("is_italic", False)),
                    font_name=str(ld.get("font_name", "")),
                    source=str(ld.get("source", "digital")),
                    ocr_confidence=ld.get("ocr_confidence"),
                    column_index=int(ld.get("column_index", 0)),
                    right_aligned_text=ld.get("right_aligned_text"),
                    text_color=int(ld.get("text_color", 0)),
                    has_decoration=bool(ld.get("has_decoration", False)),
                )
                for ld in entry.get("lines", [])
            ]
            tables = [
                TableRegion(
                    page_number=int(td.get("page_number", pnum)),
                    x0=float(td["x0"]),
                    y0=float(td["y0"]),
                    x1=float(td["x1"]),
                    y1=float(td["y1"]),
                    rows=td.get("rows", []),
                )
                for td in entry.get("tables", [])
            ]
            out[pnum] = PageExtraction(
                page_number=pnum,
                width=float(entry.get("width", 595.0)),
                height=float(entry.get("height", 842.0)),
                extraction_method=str(entry.get("extraction_method", "digital")),
                extraction_status=str(entry.get("extraction_status", "completed")),
                ocr_confidence=entry.get("ocr_confidence"),
                raw_text_length=int(entry.get("raw_text_length", 0)),
                lines=lines,
                tables=tables,
                gemini_page=entry.get("gemini_page"),
            )
        return out
    except Exception:
        return {}


def _deduplicate_hybrid_lines(
    digital_lines: List[TextLine],
    ocr_lines: List[TextLine],
) -> List[TextLine]:
    """Keep OCR lines on hybrid pages only when they do not overlap digital text lines."""
    if not digital_lines:
        return ocr_lines
    if not ocr_lines:
        return digital_lines

    kept: List[TextLine] = list(digital_lines)
    digital_norms = [normalize_menu_text(dl.text) for dl in digital_lines]
    for ol in ocr_lines:
        onorm = normalize_menu_text(ol.text)
        overlaps = False
        for dl, dnorm in zip(digital_lines, digital_norms):
            inter_x = max(0.0, min(ol.x1, dl.x1) - max(ol.x0, dl.x0))
            inter_y = max(0.0, min(ol.y1, dl.y1) - max(ol.y0, dl.y0))
            if inter_x > 0 and inter_y > 0:
                min_area = max(1.0, min(ol.width * ol.height, dl.width * dl.height))
                if (inter_x * inter_y) / min_area >= 0.35:
                    overlaps = True
                    break
            elif abs(ol.y_center - dl.y_center) <= max(8.0, dl.height * 0.6) and onorm and onorm == dnorm:
                overlaps = True
                break
        if not overlaps:
            kept.append(ol)
    return kept


def extract_menu_from_pdf_bytes(
    raw_bytes: bytes,
    filename: str = "menu.pdf",
    content_type: Optional[str] = None,
    ocr_languages: Optional[str] = None,
    max_file_size_mb: Optional[int] = None,
    on_page_done: Optional[Callable[[PageExtraction, int, int], None]] = None,
    on_progress: Optional[Callable[[dict], None]] = None,
    cached_pages: Optional[Dict[int, PageExtraction]] = None,
    use_gemini: Optional[bool] = None,
    require_gemini: bool = False,
) -> ExtractionResult:
    """
    Universal PDF menu extraction pipeline powered by Gemini multimodal parsing when enabled,
    with deterministic digital/OCR + layout parsing fallback for offline or unit-tested runs.
    Preserves lazy table parsing, bounded concurrency, live progress, and cached partial retry.
    """
    t_start = time.perf_counter()
    timings_ms: Dict[str, float] = {}

    max_mb = max_file_size_mb or settings.MENU_IMPORT_MAX_FILE_SIZE_MB
    langs = ocr_languages or settings.MENU_IMPORT_OCR_LANGUAGES

    t0 = time.perf_counter()
    total_pages = validate_pdf_bytes(
        raw_bytes,
        filename=filename,
        content_type=content_type,
        max_file_size_mb=max_mb,
    )
    timings_ms["validate_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

    t0 = time.perf_counter()
    fitz_doc = fitz.open(stream=raw_bytes, filetype="pdf")
    timings_ms["open_pdf_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

    plumber_state: Dict[str, object] = {"attempted": False, "doc": None}

    def _get_plumber_page(page_idx: int) -> Optional[object]:
        if not plumber_state["attempted"]:
            plumber_state["attempted"] = True
            plumber_state["doc"] = open_pdfplumber_doc(raw_bytes)
        pdoc = plumber_state["doc"]
        if pdoc is not None and page_idx < len(pdoc.pages):
            return pdoc.pages[page_idx]
        return None

    pages_by_idx: Dict[int, PageExtraction] = {}
    errors: List[str] = []
    processed = 0
    digital_cnt = 0
    ocr_cnt = 0
    failed_cnt = 0
    est_items = 0

    def _emit_progress(stage: str, processing_pages: List[int]) -> None:
        if on_progress:
            on_progress(
                {
                    "total_pages": total_pages,
                    "completed_pages": processed,
                    "processing_pages": processing_pages,
                    "digital_pages": digital_cnt,
                    "ocr_pages": ocr_cnt,
                    "failed_pages": failed_cnt,
                    "items_extracted_so_far": est_items,
                    "current_stage": stage,
                }
            )

    ocr_patched = ocr_extractor_mod._run_ocr_render_and_recognize.__module__ != "backend.app.services.menu_import.ocr_extractor"
    should_try_gemini = (use_gemini is True) or (use_gemini is None and is_gemini_enabled() and not ocr_patched)

    phase1_records: List[tuple] = []
    page_hints: Dict[int, dict] = {}
    ocr_pending: List[tuple] = []

    try:
        t_dig0 = time.perf_counter()
        _emit_progress("Extracting digital text & tables", list(range(1, total_pages + 1)))

        # Phase 1: Collect cached completed pages and run fast digital extraction across uncached pages
        for idx in range(total_pages):
            page_num = idx + 1
            if cached_pages and page_num in cached_pages and cached_pages[page_num].extraction_status == "completed":
                cached = cached_pages[page_num]
                phase1_records.append(("cached", idx, page_num, cached))
                continue

            try:
                _emit_progress("Extracting digital text & tables", [page_num])
                fitz_page = fitz_doc[idx]
                pw = float(fitz_page.rect.width)
                ph = float(fitz_page.rect.height)
                digital_lines, tables, needs_ocr = extract_digital_page(
                    fitz_page,
                    page_number=page_num,
                    plumber_page_provider=lambda i=idx: _get_plumber_page(i),
                )
                method = "hybrid" if (needs_ocr and (digital_lines or tables)) else ("ocr" if needs_ocr else ("digital" if (digital_lines or tables) else "none"))
                page_hints[page_num] = {
                    "width": pw,
                    "height": ph,
                    "digital_lines": digital_lines,
                    "tables": tables,
                    "needs_ocr": needs_ocr,
                    "method": method,
                }
                phase1_records.append(("ok", idx, page_num, pw, ph, digital_lines, tables, needs_ocr))
            except Exception as exc:
                page_hints[page_num] = {
                    "width": 595.0,
                    "height": 842.0,
                    "failed_in_phase1": True,
                    "error": str(exc),
                }
                phase1_records.append(("err", idx, page_num, str(exc)))

        timings_ms["digital_and_tables_ms"] = round((time.perf_counter() - t_dig0) * 1000.0, 2)

        if should_try_gemini:
            t_gem0 = time.perf_counter()
            try:
                gem_pages, gem_cats, gem_tree, gem_errors = parse_pdf_with_gemini(
                    raw_bytes=raw_bytes,
                    page_hints=page_hints,
                    total_pages=total_pages,
                    cached_pages=cached_pages,
                    on_page_done=on_page_done,
                    on_progress=on_progress,
                    require_gemini=require_gemini,
                )
                timings_ms["gemini_ms"] = round((time.perf_counter() - t_gem0) * 1000.0, 2)
                _emit_progress("Detecting duplicates", [])
                t_dup0 = time.perf_counter()
                detect_duplicates(gem_cats)
                timings_ms["duplicate_detection_ms"] = round((time.perf_counter() - t_dup0) * 1000.0, 2)
                timings_ms["total_extraction_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
                return ExtractionResult(
                    total_pages=total_pages,
                    processed_pages=sum(1 for p in gem_pages if p.extraction_status != "pending"),
                    pages=gem_pages,
                    categories=gem_cats,
                    errors=gem_errors,
                    timings_ms=timings_ms,
                    parser_engine="gemini",
                    structured_menu=gem_tree,
                )
            except GeminiUnavailableError as exc:
                timings_ms["gemini_ms"] = round((time.perf_counter() - t_gem0) * 1000.0, 2)
                timings_ms["gemini_fallback"] = str(exc)
                logger.warning("Gemini parser unavailable for %s; falling back to local OCR: %s", filename, exc)
                if require_gemini:
                    raise

        # Local fallback path: materialize Phase 1 cached/digital/error results cleanly
        for rec in phase1_records:
            kind = rec[0]
            if kind == "cached":
                _, idx, page_num, cached = rec
                pages_by_idx[idx] = cached
                processed += 1
                if cached.extraction_method in ("ocr", "hybrid"):
                    ocr_cnt += 1
                elif cached.extraction_method == "digital":
                    digital_cnt += 1
                est_items += _estimate_page_items(cached)
                if on_page_done:
                    on_page_done(cached, processed, total_pages)
                _emit_progress("Reusing previously completed pages", [])
            elif kind == "err":
                _, idx, page_num, err_str = rec
                page_res = PageExtraction(
                    page_number=page_num,
                    width=0.0,
                    height=0.0,
                    extraction_status="failed",
                    error_message=err_str,
                )
                errors.append(f"Page {page_num}: {err_str}")
                failed_cnt += 1
                pages_by_idx[idx] = page_res
                processed += 1
                if on_page_done:
                    on_page_done(page_res, processed, total_pages)
                _emit_progress("Extracting digital text & tables", [])
            else:
                _, idx, page_num, pw, ph, digital_lines, tables, needs_ocr = rec
                if needs_ocr:
                    ocr_pending.append((idx, page_num, pw, ph, digital_lines, tables))
                    continue
                page_res = PageExtraction(page_number=page_num, width=pw, height=ph)
                if digital_lines or tables:
                    page_res.extraction_method = "digital"
                    combined_lines = digital_lines
                else:
                    page_res.extraction_method = "none"
                    combined_lines = []
                page_res.tables = tables
                page_res.lines = order_page_lines_by_layout(combined_lines, pw)
                page_res.raw_text_length = sum(len(l.text) for l in page_res.lines)
                page_res.extraction_status = "completed"
                digital_cnt += 1
                est_items += _estimate_page_items(page_res)
                pages_by_idx[idx] = page_res
                processed += 1
                if on_page_done:
                    on_page_done(page_res, processed, total_pages)
                _emit_progress("Extracting digital text & tables", [])

        # Phase 2: Bounded parallel OCR strictly on pages that need it
        t_ocr0 = time.perf_counter()
        if ocr_pending:
            active_ocr_pages = {item[1] for item in ocr_pending}
            _emit_progress("Running OCR on scanned pages", sorted(active_ocr_pages))

            def _finalize_ocr_page(
                idx: int,
                page_num: int,
                width: float,
                height: float,
                digital_lines: List[TextLine],
                tables: List[TableRegion],
                ocr_lines: List[TextLine],
                ocr_conf: Optional[float],
                ocr_err: Optional[Exception],
            ) -> PageExtraction:
                nonlocal processed, ocr_cnt, digital_cnt, failed_cnt, est_items
                page_res = PageExtraction(page_number=page_num, width=width, height=height)
                if ocr_err is not None and not digital_lines and not tables:
                    page_res.extraction_status = "failed"
                    page_res.error_message = f"OCR failed on page {page_num}: {ocr_err}"
                    errors.append(f"Page {page_num}: {page_res.error_message}")
                    failed_cnt += 1
                else:
                    if ocr_err is not None:
                        page_res.error_message = f"OCR supplement failed: {ocr_err}"
                    if digital_lines and ocr_lines:
                        page_res.extraction_method = "hybrid"
                        combined = _deduplicate_hybrid_lines(digital_lines, ocr_lines)
                        ocr_cnt += 1
                    elif ocr_lines:
                        page_res.extraction_method = "ocr"
                        combined = ocr_lines
                        ocr_cnt += 1
                    elif digital_lines or tables:
                        page_res.extraction_method = "digital"
                        combined = digital_lines
                        digital_cnt += 1
                    else:
                        page_res.extraction_method = "none"
                        combined = []

                    page_res.ocr_confidence = ocr_conf
                    page_res.tables = tables
                    page_res.lines = order_page_lines_by_layout(combined, width)
                    page_res.raw_text_length = sum(len(l.text) for l in page_res.lines)
                    page_res.extraction_status = "completed"
                    est_items += _estimate_page_items(page_res)

                pages_by_idx[idx] = page_res
                processed += 1
                active_ocr_pages.discard(page_num)
                if on_page_done:
                    on_page_done(page_res, processed, total_pages)
                _emit_progress("Running OCR on scanned pages", sorted(active_ocr_pages))
                return page_res

            if len(ocr_pending) == 1:
                idx, page_num, w, h, dlines, tbls = ocr_pending[0]
                try:
                    olines, oconf = extract_ocr_page(fitz_doc[idx], page_num, ocr_languages=langs)
                    oerr = None
                except Exception as exc:
                    olines, oconf, oerr = [], None, exc
                _finalize_ocr_page(idx, page_num, w, h, dlines, tbls, olines, oconf, oerr)
            else:
                max_workers = max(1, min(3, settings.MENU_IMPORT_OCR_WORKERS, len(ocr_pending)))
                tl_state = threading.local()
                tl_docs: List[fitz.Document] = []
                tl_lock = threading.Lock()

                def _ocr_worker(item: tuple):
                    w_idx, w_pnum, w_w, w_h, w_dl, w_tbl = item
                    try:
                        w_doc = getattr(tl_state, "doc", None)
                        if w_doc is None:
                            w_doc = fitz.open(stream=raw_bytes, filetype="pdf")
                            tl_state.doc = w_doc
                            with tl_lock:
                                tl_docs.append(w_doc)
                        olines, oconf = extract_ocr_page(w_doc[w_idx], w_pnum, ocr_languages=langs)
                        return item, olines, oconf, None
                    except Exception as exc:
                        return item, [], None, exc

                try:
                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        futures = [pool.submit(_ocr_worker, it) for it in ocr_pending]
                        for fut in as_completed(futures):
                            (w_idx, w_pnum, w_w, w_h, w_dl, w_tbl), olines, oconf, oerr = fut.result()
                            _finalize_ocr_page(w_idx, w_pnum, w_w, w_h, w_dl, w_tbl, olines, oconf, oerr)
                finally:
                    for w_doc in tl_docs:
                        try:
                            w_doc.close()
                        except Exception:
                            pass

        timings_ms["ocr_ms"] = round((time.perf_counter() - t_ocr0) * 1000.0, 2)
    finally:
        fitz_doc.close()
        if plumber_state["doc"] is not None:
            try:
                plumber_state["doc"].close()
            except Exception:
                pass

    pages = [pages_by_idx[i] for i in range(total_pages)]

    _emit_progress("Analyzing layout & parsing menu items", [])
    t_parse0 = time.perf_counter()
    categories = parse_ordered_pages(pages)
    timings_ms["parse_ms"] = round((time.perf_counter() - t_parse0) * 1000.0, 2)

    est_items = sum(len(c.items) for c in categories)
    _emit_progress("Detecting duplicates", [])
    t_dup0 = time.perf_counter()
    detect_duplicates(categories)
    timings_ms["duplicate_detection_ms"] = round((time.perf_counter() - t_dup0) * 1000.0, 2)

    timings_ms["total_extraction_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
    fallback_engine = "local_ocr_fallback" if "gemini_fallback" in timings_ms else "hybrid_local"
    return ExtractionResult(
        total_pages=total_pages,
        processed_pages=processed,
        pages=pages,
        categories=categories,
        errors=errors,
        timings_ms=timings_ms,
        parser_engine=fallback_engine,
    )


def persist_import_items_to_catalog(
    db: Session,
    job: MenuImportJob,
    items_to_approve: List[MenuImportItem],
    chosen_station_id: Optional[str] = None,
    tax_rate_percent: Optional[float] = None,
    cat_name_lookup: Optional[Dict[str, str]] = None,
    var_lookup: Optional[Dict[str, List[MenuImportVariant]]] = None,
) -> Dict[str, int]:
    """
    Save validated MenuImportItem records into production FoodCategory, MenuItem,
    and MenuVariant tables safely without creating duplicate categories or dishes.
    """
    stations = db.query(KitchenStation).filter(KitchenStation.is_active == True).all()
    if not stations:
        raise ValueError("No active kitchen stations configured.")

    station_by_code: Dict[str, KitchenStation] = {s.code.upper(): s for s in stations}
    default_station = (
        next((s for s in stations if s.id == chosen_station_id), None) if chosen_station_id else None
    )
    if chosen_station_id and not default_station:
        raise ValueError("Invalid kitchen_station_id.")

    tax_rate = float(tax_rate_percent if tax_rate_percent is not None else job.tax_rate_percent)

    existing_cats = {normalize_menu_text(c.name): c for c in db.query(FoodCategory).all()}
    next_display_order = max((c.display_order for c in existing_cats.values()), default=0) + 1
    existing_codes = {m.code.upper() for m in db.query(MenuItem.code).all()}
    existing_items_by_pair: Dict[tuple, List[MenuItem]] = {}
    for m in db.query(MenuItem).options(joinedload(MenuItem.variants)).all():
        existing_items_by_pair.setdefault((m.category_id, normalize_menu_text(m.name)), []).append(m)

    categories_created = 0
    items_created = 0
    items_skipped = 0
    code_seq = 1

    for imp_item in items_to_approve:
        raw_cat_name = (
            cat_name_lookup.get(imp_item.category_id)
            if cat_name_lookup is not None
            else (imp_item.category.category_name if imp_item.category else None)
        )
        cat_name = (raw_cat_name or "General").strip()[:100]
        cat_key = normalize_menu_text(cat_name)
        prod_cat = existing_cats.get(cat_key)
        if not prod_cat:
            prod_cat = FoodCategory(
                id=str(uuid.uuid4()),
                name=cat_name,
                display_order=next_display_order,
                is_active=True,
            )
            db.add(prod_cat)
            existing_cats[cat_key] = prod_cat
            next_display_order += 1
            categories_created += 1

        imp_variants = (
            var_lookup.get(imp_item.id, [])
            if var_lookup is not None
            else list(imp_item.variants or [])
        )
        pair_key = (prod_cat.id, normalize_menu_text(imp_item.item_name))
        imp_var_set = {(v.variant_name.casefold(), int(v.price_paise)) for v in imp_variants}
        matched_existing: Optional[MenuItem] = None
        for ex_item in existing_items_by_pair.get(pair_key, []):
            ex_var_set = {(v.variant_name.casefold(), int(v.price_paise)) for v in (ex_item.variants or [])}
            if int(ex_item.base_price_paise) == int(imp_item.price_paise) and ex_var_set == imp_var_set:
                matched_existing = ex_item
                break
        if matched_existing is not None:
            imp_item.review_status = "approved"
            items_skipped += 1
            continue

        station = resolve_kitchen_station(
            imp_item.kitchen_station_id,
            default_station,
            prod_cat.name,
            imp_item.item_name,
            stations,
            station_by_code,
        )
        candidate_code, code_seq = generate_unique_menu_code(imp_item.item_code, existing_codes, code_seq)

        prod_item_id = str(uuid.uuid4())
        prod_item = MenuItem(
            id=prod_item_id,
            category_id=prod_cat.id,
            kitchen_station_id=station.id,
            name=imp_item.item_name.strip()[:150],
            code=candidate_code,
            description=imp_item.description,
            base_price_paise=int(imp_item.price_paise),
            tax_rate_percent=tax_rate,
            is_veg=True if imp_item.is_veg is None else bool(imp_item.is_veg),
            is_available=True,
        )
        db.add(prod_item)

        for imp_var in imp_variants:
            prod_item.variants.append(
                MenuVariant(
                    id=str(uuid.uuid4()),
                    menu_item_id=prod_item_id,
                    variant_name=imp_var.variant_name,
                    price_paise=int(imp_var.price_paise),
                )
            )

        existing_items_by_pair.setdefault(pair_key, []).append(prod_item)
        imp_item.review_status = "approved"
        imp_item.approved_menu_item_id = prod_item_id
        items_created += 1

    return {
        "categories_created": categories_created,
        "items_created": items_created,
        "items_skipped": items_skipped,
    }


def process_menu_import_job(
    db: Session,
    job_id: str,
    retry_failed_only: bool = False,
    auto_import: bool = False,
) -> None:
    """
    Execute extraction for a MenuImportJob and persist staged review records using
    batched DB inserts, live progress reporting, and failed-page-only retry support.
    """
    t_job0 = time.perf_counter()
    job = db.query(MenuImportJob).filter(MenuImportJob.id == job_id).first()
    if not job:
        return

    cache_path = f"{job.file_path}.pages_cache.json"
    existing_pages_by_num: Dict[int, MenuImportPage] = {}
    cached_pages: Optional[Dict[int, PageExtraction]] = None

    if retry_failed_only:
        existing_rows = db.query(MenuImportPage).filter(MenuImportPage.import_job_id == job_id).all()
        existing_pages_by_num = {r.page_number: r for r in existing_rows}
        raw_cache = _load_page_cache(cache_path)
        if existing_pages_by_num and raw_cache:
            cached_pages = {
                pnum: raw_cache[pnum]
                for pnum, row in existing_pages_by_num.items()
                if row.extraction_status == "completed" and pnum in raw_cache
            }
        # Only reset page rows that actually need re-extraction; delete old categories before re-saving
        completed_so_far = len(cached_pages) if cached_pages else 0
        job.processing_status = "processing"
        job.processed_pages = completed_so_far
        job.error_message = None
        db.commit()
    else:
        job.processing_status = "processing"
        job.processed_pages = 0
        job.error_message = None
        item_ids_subq = db.query(MenuImportItem.id).filter(MenuImportItem.import_job_id == job_id)
        db.query(MenuImportVariant).filter(MenuImportVariant.import_item_id.in_(item_ids_subq)).delete(
            synchronize_session=False
        )
        db.query(MenuImportItem).filter(MenuImportItem.import_job_id == job_id).delete(
            synchronize_session=False
        )
        db.query(MenuImportPage).filter(MenuImportPage.import_job_id == job_id).delete(
            synchronize_session=False
        )
        db.query(MenuImportCategory).filter(MenuImportCategory.import_job_id == job_id).delete(
            synchronize_session=False
        )
        db.commit()

    _set_job_progress(
        job.id,
        total_pages=job.total_pages or 0,
        completed_pages=job.processed_pages or 0,
        processing_pages=[],
        digital_pages=0,
        ocr_pages=0,
        failed_pages=0,
        items_extracted_so_far=0,
        current_stage="Opening PDF document",
        started_at=t_job0,
        processing_time_ms=None,
    )

    try:
        with open(job.file_path, "rb") as f:
            raw_bytes = f.read()

        pending_page_commits = {"digital_dirty": False}

        def _upsert_page_row(page_res: PageExtraction) -> None:
            existing_row = existing_pages_by_num.get(page_res.page_number)
            if existing_row is not None:
                existing_row.extraction_method = page_res.extraction_method
                existing_row.extraction_status = page_res.extraction_status
                existing_row.ocr_confidence = page_res.ocr_confidence
                existing_row.raw_text_length = page_res.raw_text_length
                existing_row.error_message = page_res.error_message
            else:
                new_row = MenuImportPage(
                    import_job_id=job.id,
                    page_number=page_res.page_number,
                    extraction_method=page_res.extraction_method,
                    extraction_status=page_res.extraction_status,
                    ocr_confidence=page_res.ocr_confidence,
                    raw_text_length=page_res.raw_text_length,
                    error_message=page_res.error_message,
                )
                db.add(new_row)
                existing_pages_by_num[page_res.page_number] = new_row

        def _on_page(page_res: PageExtraction, done: int, total: int) -> None:
            job.total_pages = total
            job.processed_pages = done
            if cached_pages and page_res.page_number in cached_pages:
                return
            _upsert_page_row(page_res)
            if page_res.extraction_method in ("ocr", "hybrid") or page_res.extraction_status == "failed":
                pending_page_commits["digital_dirty"] = False
                db.commit()
            else:
                pending_page_commits["digital_dirty"] = True

        def _on_progress(prog: dict) -> None:
            _set_job_progress(job.id, **prog)

        result = extract_menu_from_pdf_bytes(
            raw_bytes,
            filename=job.uploaded_file_name,
            ocr_languages=job.ocr_languages,
            on_page_done=_on_page,
            on_progress=_on_progress,
            cached_pages=cached_pages,
        )
        if pending_page_commits["digital_dirty"]:
            db.commit()

        # Persist completed page cache and engine metadata so partial retries and UI diagnostics stay accurate
        fallback_reason = (result.timings_ms or {}).get("gemini_fallback")
        if isinstance(fallback_reason, str) and len(fallback_reason) > 280:
            fallback_reason = fallback_reason[:277] + "..."
        _save_page_cache(
            cache_path,
            result.pages,
            parser_engine=result.parser_engine,
            fallback_reason=fallback_reason,
        )

        _set_job_progress(
            job.id,
            current_stage="Matching existing catalog & saving preview",
            items_extracted_so_far=sum(len(c.items) for c in result.categories),
        )

        t_db0 = time.perf_counter()
        if retry_failed_only:
            db.query(MenuImportCategory).filter(MenuImportCategory.import_job_id == job_id).delete()

        # Single eager query load (eliminates N+1 lazy loads on category and variants)
        existing_db_cats = [
            (cid, cname) for cid, cname in db.query(FoodCategory.id, FoodCategory.name).all()
        ]
        existing_db_items = [
            (
                m.id,
                m.name,
                m.category.name if m.category else "",
                m.base_price_paise,
                [(v.variant_name, v.price_paise) for v in (m.variants or [])],
                m.description,
            )
            for m in db.query(MenuItem)
            .options(joinedload(MenuItem.category), joinedload(MenuItem.variants))
            .all()
        ]
        cat_catalog_matches, item_catalog_matches = match_existing_catalog_records(
            result.categories, existing_db_cats, existing_db_items
        )

        # Batch insert categories, items, and variants with explicit UUIDs (zero per-row flushes)
        cat_rows: List[MenuImportCategory] = []
        item_rows: List[MenuImportItem] = []
        var_rows: List[MenuImportVariant] = []

        for cat_idx, cat in enumerate(result.categories):
            cat_id = str(uuid.uuid4())
            cat_rows.append(
                MenuImportCategory(
                    id=cat_id,
                    import_job_id=job.id,
                    category_name=cat.name,
                    confidence=cat.confidence,
                    source_page=cat.source_page,
                    display_order=cat_idx + 1,
                    is_unclassified=cat.is_unclassified,
                    duplicate_of_id=cat_catalog_matches.get(cat.name.strip().casefold()),
                )
            )

            for item in cat.items:
                item_id = str(uuid.uuid4())
                dup_catalog_id = item_catalog_matches.get(id(item))
                flags = list(item.validation_flags or [])
                if dup_catalog_id and "existing_catalog_match" not in flags:
                    flags.append("existing_catalog_match")
                needs_review = (
                    bool(flags)
                    or item.confidence < 0.70
                    or item.category_confidence < 0.65
                    or item.price_paise is None
                )
                item_rows.append(
                    MenuImportItem(
                        id=item_id,
                        import_job_id=job.id,
                        category_id=cat_id,
                        kitchen_station_id=job.kitchen_station_id,
                        item_name=item.name,
                        description=item.description,
                        price=item.price_rupees,
                        price_paise=item.price_paise,
                        confidence=item.confidence,
                        name_confidence=item.name_confidence,
                        price_confidence=item.price_confidence,
                        category_confidence=item.category_confidence,
                        source_page=item.source_page,
                        review_status="needs_review" if needs_review else "pending",
                        is_veg=item.is_veg,
                        spice_level=item.spice_level,
                        serving_size=item.serving_size,
                        item_code=item.item_code,
                        validation_flags=flags,
                        duplicate_group_id=item.duplicate_group_id,
                        duplicate_of_item_id=dup_catalog_id,
                        is_selected=not item.is_unclassified and not bool(dup_catalog_id),
                    )
                )

                for var in item.variants:
                    var_rows.append(
                        MenuImportVariant(
                            id=str(uuid.uuid4()),
                            import_item_id=item_id,
                            variant_name=var.variant_name,
                            price=var.price_rupees,
                            price_paise=var.price_paise,
                        )
                    )

        if cat_rows:
            db.add_all(cat_rows)
        if item_rows:
            db.add_all(item_rows)
        if var_rows:
            db.add_all(var_rows)

        has_failed_pages = any(p.extraction_status == "failed" for p in result.pages)
        has_any_items = bool(item_rows)

        saved_items_count = 0
        categories_created_count = 0
        duplicate_skipped_count = 0

        if auto_import and item_rows:
            _set_job_progress(job.id, current_stage="Saving valid menu items directly to catalog")
            cat_by_id = {c.id: c for c in cat_rows}
            vars_by_item: Dict[str, List[MenuImportVariant]] = {}
            for vr in var_rows:
                vars_by_item.setdefault(vr.import_item_id, []).append(vr)

            seen_dup_groups: set = set()
            valid_auto_items: List[MenuImportItem] = []
            for it in item_rows:
                cat_obj = cat_by_id.get(it.category_id)
                flags = it.validation_flags or []
                is_unclass = bool(cat_obj and cat_obj.is_unclassified) or ("unclassified_category" in flags)
                if is_unclass or ("uncertain_category" in flags) or ("low_ocr_confidence" in flags):
                    continue
                if it.price_paise is None or it.price_paise < 0 or ("missing_price" in flags):
                    continue
                if "existing_catalog_match" in flags or it.duplicate_of_item_id:
                    continue
                if "possible_duplicate" in flags and it.duplicate_group_id:
                    if it.duplicate_group_id in seen_dup_groups:
                        continue
                    seen_dup_groups.add(it.duplicate_group_id)
                valid_auto_items.append(it)

            if valid_auto_items:
                save_stats = persist_import_items_to_catalog(
                    db=db,
                    job=job,
                    items_to_approve=valid_auto_items,
                    chosen_station_id=job.kitchen_station_id,
                    tax_rate_percent=job.tax_rate_percent,
                    cat_name_lookup={c.id: c.category_name for c in cat_rows},
                    var_lookup=vars_by_item,
                )
                categories_created_count = save_stats["categories_created"]
                saved_items_count = save_stats["items_created"]
                duplicate_skipped_count = save_stats["items_skipped"]

        missing_price_count = sum(
            1 for it in item_rows
            if it.review_status != "approved" and (it.price_paise is None or "missing_price" in (it.validation_flags or []))
        )
        needs_category_count = sum(
            1 for it in item_rows
            if it.review_status != "approved" and (
                next((c.is_unclassified for c in cat_rows if c.id == it.category_id), False)
                or "unclassified_category" in (it.validation_flags or [])
                or "uncertain_category" in (it.validation_flags or [])
            )
        )
        possible_duplicate_count = sum(
            1 for it in item_rows
            if it.duplicate_group_id is not None or it.duplicate_of_item_id is not None or "possible_duplicate" in (it.validation_flags or [])
        )
        unresolved_items_count = sum(1 for it in item_rows if it.review_status != "approved")

        if not has_any_items and has_failed_pages:
            job.processing_status = "failed"
            job.error_message = "; ".join(result.errors) or "Extraction failed on all pages."
        elif has_failed_pages:
            job.processing_status = "partially_completed"
            job.error_message = "; ".join(result.errors)
        elif auto_import and unresolved_items_count == 0 and has_any_items:
            job.processing_status = "approved"
        else:
            job.processing_status = "ready_for_review"

        job.completed_at = datetime.now(timezone.utc)
        db.commit()

        db_ms = round((time.perf_counter() - t_db0) * 1000.0, 2)
        total_ms = int(round((time.perf_counter() - t_job0) * 1000.0))
        result.timings_ms["db_save_ms"] = db_ms
        _set_job_progress(
            job.id,
            total_pages=result.total_pages,
            completed_pages=sum(1 for p in result.pages if p.extraction_status == "completed"),
            processing_pages=[],
            digital_pages=sum(1 for p in result.pages if p.extraction_method == "digital"),
            ocr_pages=sum(1 for p in result.pages if p.extraction_method in ("ocr", "hybrid")),
            failed_pages=sum(1 for p in result.pages if p.extraction_status == "failed"),
            items_extracted_so_far=len(item_rows),
            current_stage="Partially completed" if has_failed_pages else "Completed",
            processing_time_ms=total_ms,
            auto_imported=bool(auto_import),
            saved_items_count=saved_items_count,
            categories_created_count=categories_created_count,
            duplicate_skipped_count=duplicate_skipped_count,
            missing_price_count=missing_price_count,
            needs_category_count=needs_category_count,
            possible_duplicate_count=possible_duplicate_count,
            unresolved_items_count=unresolved_items_count,
            parser_engine=result.parser_engine,
            fallback_reason=fallback_reason,
            timings_ms=result.timings_ms,
        )
    except PDFValidationError as exc:
        job.processing_status = "failed"
        job.error_message = exc.message
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        _set_job_progress(
            job.id,
            current_stage="Failed",
            processing_pages=[],
            processing_time_ms=int(round((time.perf_counter() - t_job0) * 1000.0)),
        )
    except Exception as exc:
        job.processing_status = "failed"
        job.error_message = f"Unexpected extraction error: {exc}"
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        _set_job_progress(
            job.id,
            current_stage="Failed",
            processing_pages=[],
            processing_time_ms=int(round((time.perf_counter() - t_job0) * 1000.0)),
        )
