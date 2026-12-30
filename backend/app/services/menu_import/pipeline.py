from datetime import datetime, timezone
from typing import Callable, Optional

import fitz
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.menu_import import (
    MenuImportCategory,
    MenuImportItem,
    MenuImportJob,
    MenuImportPage,
    MenuImportVariant,
)
from backend.app.services.menu_import.digital_extractor import (
    extract_digital_page,
    open_pdfplumber_doc,
)
from backend.app.services.menu_import.duplicate_detector import detect_duplicates
from backend.app.services.menu_import.layout_analyzer import order_page_lines_by_layout
from backend.app.services.menu_import.menu_parser import parse_ordered_pages
from backend.app.services.menu_import.models import ExtractionResult, PageExtraction
from backend.app.services.menu_import.ocr_extractor import extract_ocr_page
from backend.app.services.menu_import.pdf_validator import PDFValidationError, validate_pdf_bytes


def extract_menu_from_pdf_bytes(
    raw_bytes: bytes,
    filename: str = "menu.pdf",
    content_type: Optional[str] = None,
    ocr_languages: Optional[str] = None,
    max_file_size_mb: Optional[int] = None,
    on_page_done: Optional[Callable[[PageExtraction, int, int], None]] = None,
) -> ExtractionResult:
    """
    Hybrid page-by-page PDF extraction pipeline:
    Validation -> Per-Page Digital/OCR Detection -> Layout & Column Ordering
    -> Category/Dish/Price/Variant Parsing -> Duplicate Detection.
    """
    max_mb = max_file_size_mb or settings.MENU_IMPORT_MAX_FILE_SIZE_MB
    langs = ocr_languages or settings.MENU_IMPORT_OCR_LANGUAGES
    total_pages = validate_pdf_bytes(
        raw_bytes,
        filename=filename,
        content_type=content_type,
        max_file_size_mb=max_mb,
    )

    fitz_doc = fitz.open(stream=raw_bytes, filetype="pdf")
    plumber_doc = open_pdfplumber_doc(raw_bytes)
    pages: list[PageExtraction] = []
    errors: list[str] = []
    processed = 0

    try:
        for idx in range(total_pages):
            page_num = idx + 1
            page_res = PageExtraction(page_number=page_num, width=0.0, height=0.0)
            try:
                fitz_page = fitz_doc[idx]
                page_res.width = float(fitz_page.rect.width)
                page_res.height = float(fitz_page.rect.height)
                plumber_page = plumber_doc.pages[idx] if (plumber_doc and idx < len(plumber_doc.pages)) else None

                digital_lines, tables, needs_ocr = extract_digital_page(fitz_page, plumber_page, page_num)
                ocr_lines = []
                ocr_conf = None

                if needs_ocr:
                    try:
                        ocr_lines, ocr_conf = extract_ocr_page(fitz_page, page_num, ocr_languages=langs)
                    except Exception as ocr_exc:
                        if not digital_lines:
                            raise RuntimeError(f"OCR failed on page {page_num}: {ocr_exc}") from ocr_exc
                        page_res.error_message = f"OCR supplement failed: {ocr_exc}"

                if digital_lines and ocr_lines:
                    page_res.extraction_method = "hybrid"
                    combined_lines = digital_lines + ocr_lines
                elif ocr_lines:
                    page_res.extraction_method = "ocr"
                    combined_lines = ocr_lines
                elif digital_lines or tables:
                    page_res.extraction_method = "digital"
                    combined_lines = digital_lines
                else:
                    page_res.extraction_method = "none"
                    combined_lines = []

                page_res.ocr_confidence = ocr_conf
                page_res.tables = tables
                page_res.lines = order_page_lines_by_layout(combined_lines, page_res.width)
                page_res.raw_text_length = sum(len(l.text) for l in page_res.lines)
                page_res.extraction_status = "completed"
            except Exception as exc:
                page_res.extraction_status = "failed"
                page_res.error_message = str(exc)
                errors.append(f"Page {page_num}: {exc}")

            pages.append(page_res)
            processed += 1
            if on_page_done:
                on_page_done(page_res, processed, total_pages)
    finally:
        fitz_doc.close()
        if plumber_doc is not None:
            try:
                plumber_doc.close()
            except Exception:
                pass

    categories = parse_ordered_pages(pages)
    detect_duplicates(categories)

    return ExtractionResult(
        total_pages=total_pages,
        processed_pages=processed,
        pages=pages,
        categories=categories,
        errors=errors,
    )


def process_menu_import_job(db: Session, job_id: str) -> None:
    """Execute extraction for a MenuImportJob and persist staged review records."""
    job = db.query(MenuImportJob).filter(MenuImportJob.id == job_id).first()
    if not job:
        return

    job.processing_status = "processing"
    job.processed_pages = 0
    job.error_message = None
    # Clear any previous staged records on retry
    db.query(MenuImportPage).filter(MenuImportPage.import_job_id == job_id).delete()
    db.query(MenuImportCategory).filter(MenuImportCategory.import_job_id == job_id).delete()
    db.commit()

    try:
        with open(job.file_path, "rb") as f:
            raw_bytes = f.read()

        def _on_page(page_res: PageExtraction, done: int, total: int) -> None:
            job.total_pages = total
            job.processed_pages = done
            db.add(
                MenuImportPage(
                    import_job_id=job.id,
                    page_number=page_res.page_number,
                    extraction_method=page_res.extraction_method,
                    extraction_status=page_res.extraction_status,
                    ocr_confidence=page_res.ocr_confidence,
                    raw_text_length=page_res.raw_text_length,
                    error_message=page_res.error_message,
                )
            )
            db.commit()

        result = extract_menu_from_pdf_bytes(
            raw_bytes,
            filename=job.uploaded_file_name,
            ocr_languages=job.ocr_languages,
            on_page_done=_on_page,
        )

        for cat_idx, cat in enumerate(result.categories):
            cat_row = MenuImportCategory(
                import_job_id=job.id,
                category_name=cat.name,
                confidence=cat.confidence,
                source_page=cat.source_page,
                display_order=cat_idx + 1,
                is_unclassified=cat.is_unclassified,
            )
            db.add(cat_row)
            db.flush()

            for item in cat.items:
                needs_review = bool(item.validation_flags) or item.confidence < 0.70 or item.price_paise is None
                item_row = MenuImportItem(
                    import_job_id=job.id,
                    category_id=cat_row.id,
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
                    validation_flags=item.validation_flags,
                    duplicate_group_id=item.duplicate_group_id,
                    is_selected=not item.is_unclassified,
                )
                db.add(item_row)
                db.flush()

                for var in item.variants:
                    db.add(
                        MenuImportVariant(
                            import_item_id=item_row.id,
                            variant_name=var.variant_name,
                            price=var.price_rupees,
                            price_paise=var.price_paise,
                        )
                    )

        has_failed_pages = any(p.extraction_status == "failed" for p in result.pages)
        has_any_items = any(c.items for c in result.categories)
        if not has_any_items and has_failed_pages:
            job.processing_status = "failed"
            job.error_message = "; ".join(result.errors) or "Extraction failed on all pages."
        elif has_failed_pages:
            job.processing_status = "partially_completed"
            job.error_message = "; ".join(result.errors)
        else:
            job.processing_status = "ready_for_review"

        job.completed_at = datetime.now(timezone.utc)
        db.commit()
    except PDFValidationError as exc:
        job.processing_status = "failed"
        job.error_message = exc.message
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
    except Exception as exc:
        job.processing_status = "failed"
        job.error_message = f"Unexpected extraction error: {exc}"
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
