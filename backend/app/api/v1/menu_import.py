import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, joinedload

from backend.app.api.deps import RequireRoles, get_db
from backend.app.auth.security import decode_token
from backend.app.config import settings
from backend.app.database.session import SessionLocal
from backend.app.models.kitchen import KitchenStation
from backend.app.models.menu_import import (
    MenuImportCategory,
    MenuImportItem,
    MenuImportJob,
    MenuImportVariant,
)
from backend.app.models.restaurant import FoodCategory, MenuItem, MenuVariant
from backend.app.models.user import User
from backend.app.schemas.menu_import import (
    CategoriesBatchUpdateRequest,
    MenuImportApproveRequest,
    MenuImportCategoryResponse,
    MenuImportItemCreateRequest,
    MenuImportItemResponse,
    MenuImportItemUpdateRequest,
    MenuImportJobResponse,
    MenuImportPreviewResponse,
    MenuImportPreviewSummary,
    MenuImportVariantSchema,
)
from backend.app.services.menu_import.duplicate_detector import normalize_menu_text
from backend.app.services.menu_import.pdf_validator import PDFValidationError, validate_pdf_bytes
from backend.app.services.menu_import.pipeline import (
    get_job_live_progress,
    load_page_cache_meta,
    persist_import_items_to_catalog,
    process_menu_import_job,
)
from backend.app.services.menu_pdf_parser import (
    generate_unique_menu_code,
    infer_station_code,
    resolve_kitchen_station,
)
from backend.app.sockets.connection_manager import manager

router = APIRouter(prefix="/menu-import", tags=["Menu PDF Import"])


def _run_job_in_background(job_id: str, retry_failed_only: bool = False, auto_import: bool = False) -> None:
    db = SessionLocal()
    try:
        process_menu_import_job(
            db,
            job_id,
            retry_failed_only=retry_failed_only,
            auto_import=auto_import,
        )
    finally:
        db.close()


def _serialize_job_status(db: Session, job: MenuImportJob) -> MenuImportJobResponse:
    pages = job.pages or []
    live = get_job_live_progress(job.id)
    digital_db = sum(1 for p in pages if p.extraction_method == "digital")
    ocr_db = sum(1 for p in pages if p.extraction_method in ("ocr", "hybrid"))
    failed_db = sum(1 for p in pages if p.extraction_status == "failed")
    completed_db = sum(1 for p in pages if p.extraction_status == "completed")

    resp = MenuImportJobResponse.model_validate(job)
    if live:
        resp.total_pages = live.get("total_pages") or resp.total_pages
        resp.completed_pages = int(live.get("completed_pages", completed_db))
        resp.processed_pages = max(resp.processed_pages, resp.completed_pages)
        resp.processing_pages = list(live.get("processing_pages") or [])
        resp.digital_pages = int(live.get("digital_pages", digital_db))
        resp.ocr_pages = int(live.get("ocr_pages", ocr_db))
        resp.failed_pages = int(live.get("failed_pages", failed_db))
        resp.items_extracted_so_far = int(live.get("items_extracted_so_far", 0))
        resp.current_stage = str(live.get("current_stage") or job.processing_status)
        resp.processing_time_ms = live.get("processing_time_ms")
        resp.auto_imported = bool(live.get("auto_imported", False))
        resp.saved_items_count = int(live.get("saved_items_count", 0))
        resp.categories_created_count = int(live.get("categories_created_count", 0))
        resp.duplicate_skipped_count = int(live.get("duplicate_skipped_count", 0))
        resp.missing_price_count = int(live.get("missing_price_count", 0))
        resp.needs_category_count = int(live.get("needs_category_count", 0))
        resp.possible_duplicate_count = int(live.get("possible_duplicate_count", 0))
        resp.unresolved_items_count = int(live.get("unresolved_items_count", 0))
        if live.get("parser_engine"):
            resp.parser_engine = str(live["parser_engine"])
        if live.get("fallback_reason"):
            resp.fallback_reason = str(live["fallback_reason"])
    else:
        cache_meta = load_page_cache_meta(f"{job.file_path}.pages_cache.json")
        if cache_meta.get("parser_engine"):
            resp.parser_engine = str(cache_meta["parser_engine"])
        if cache_meta.get("fallback_reason"):
            resp.fallback_reason = str(cache_meta["fallback_reason"])
        resp.completed_pages = completed_db
        resp.digital_pages = digital_db
        resp.ocr_pages = ocr_db
        resp.failed_pages = failed_db
        resp.current_stage = job.processing_status
        if job.processing_status in ("ready_for_review", "partially_completed", "approved"):
            active_items = (
                db.query(MenuImportItem)
                .options(joinedload(MenuImportItem.category))
                .filter(MenuImportItem.import_job_id == job.id, MenuImportItem.is_deleted == False)
                .all()
            )
            resp.items_extracted_so_far = len(active_items)
            resp.saved_items_count = sum(
                1 for it in active_items if it.review_status == "approved" and it.approved_menu_item_id
            )
            resp.duplicate_skipped_count = sum(
                1 for it in active_items if it.review_status == "approved" and not it.approved_menu_item_id
            )
            resp.missing_price_count = sum(
                1
                for it in active_items
                if it.review_status != "approved"
                and (it.price_paise is None or "missing_price" in (it.validation_flags or []))
            )
            resp.needs_category_count = sum(
                1
                for it in active_items
                if it.review_status != "approved"
                and (
                    bool(it.category and it.category.is_unclassified)
                    or "unclassified_category" in (it.validation_flags or [])
                    or "uncertain_category" in (it.validation_flags or [])
                )
            )
            resp.possible_duplicate_count = sum(
                1
                for it in active_items
                if it.duplicate_group_id is not None
                or it.duplicate_of_item_id is not None
                or "possible_duplicate" in (it.validation_flags or [])
                or "existing_catalog_match" in (it.validation_flags or [])
            )
            resp.unresolved_items_count = sum(1 for it in active_items if it.review_status != "approved")
            resp.auto_imported = resp.saved_items_count > 0 or job.processing_status == "approved"
    return resp


def _get_job_or_404(db: Session, job_id: str) -> MenuImportJob:
    job = db.query(MenuImportJob).filter(MenuImportJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Menu import job not found.")
    return job


def _serialize_item(
    item: MenuImportItem,
    category_name: Optional[str] = None,
    stations: Optional[List[KitchenStation]] = None,
    station_by_code: Optional[Dict[str, KitchenStation]] = None,
    default_station: Optional[KitchenStation] = None,
) -> MenuImportItemResponse:
    cat_nm = category_name or (item.category.category_name if item.category else None)
    resolved_station = None
    if stations and station_by_code is not None:
        resolved_station = resolve_kitchen_station(
            item.kitchen_station_id,
            default_station,
            cat_nm or "",
            item.item_name,
            stations,
            station_by_code,
        )
    return MenuImportItemResponse(
        id=item.id,
        category_id=item.category_id,
        category_name=cat_nm,
        kitchen_station_id=resolved_station.id if resolved_station else item.kitchen_station_id,
        kitchen_station_name=resolved_station.name if resolved_station else None,
        item_name=item.item_name,
        description=item.description,
        price=item.price,
        price_paise=item.price_paise,
        confidence=item.confidence,
        name_confidence=item.name_confidence,
        price_confidence=item.price_confidence,
        category_confidence=item.category_confidence,
        source_page=item.source_page,
        review_status=item.review_status,
        is_veg=item.is_veg,
        spice_level=item.spice_level,
        serving_size=item.serving_size,
        item_code=item.item_code,
        validation_flags=item.validation_flags or [],
        duplicate_group_id=item.duplicate_group_id,
        duplicate_of_item_id=item.duplicate_of_item_id,
        is_selected=item.is_selected,
        is_deleted=item.is_deleted,
        approved_menu_item_id=item.approved_menu_item_id,
        variants=[
            MenuImportVariantSchema(
                id=v.id,
                variant_name=v.variant_name,
                price=v.price,
                price_paise=v.price_paise,
            )
            for v in (item.variants or [])
        ],
    )


@router.post("/upload", response_model=MenuImportJobResponse)
async def upload_menu_pdf(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    kitchen_station_id: Optional[str] = Form(None),
    tax_rate_percent: float = Form(5.0),
    ocr_languages: Optional[str] = Form(None),
    auto_import: bool = Form(False),
    current_user: User = Depends(RequireRoles(["admin"])),
    db: Session = Depends(get_db),
):
    filename = (file.filename or "menu.pdf").strip()
    raw_bytes = await file.read()

    try:
        total_pages = validate_pdf_bytes(
            raw_bytes,
            filename=filename,
            content_type=file.content_type,
            max_file_size_mb=settings.MENU_IMPORT_MAX_FILE_SIZE_MB,
        )
    except PDFValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.message)

    if kitchen_station_id:
        station = db.query(KitchenStation).filter(KitchenStation.id == kitchen_station_id).first()
        if not station:
            raise HTTPException(status_code=400, detail="Invalid kitchen_station_id.")

    upload_dir = Path(settings.MENU_IMPORT_UPLOAD_DIR)
    upload_dir.mkdir(parents=True, exist_ok=True)
    job_id = str(uuid.uuid4())
    safe_name = f"{job_id}.pdf"
    file_path = upload_dir / safe_name
    file_path.write_bytes(raw_bytes)

    retention_days = max(1, settings.MENU_IMPORT_RETENTION_DAYS)
    job = MenuImportJob(
        id=job_id,
        uploaded_file_name=filename,
        file_path=str(file_path),
        file_size_bytes=len(raw_bytes),
        processing_status="pending",
        total_pages=total_pages,
        processed_pages=0,
        tax_rate_percent=float(tax_rate_percent),
        kitchen_station_id=kitchen_station_id,
        ocr_languages=(ocr_languages or settings.MENU_IMPORT_OCR_LANGUAGES).strip() or "eng",
        created_by=current_user.id,
        retention_expires_at=datetime.now(timezone.utc) + timedelta(days=retention_days),
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    background_tasks.add_task(_run_job_in_background, job.id, False, auto_import)
    resp = _serialize_job_status(db, job)
    resp.auto_imported = bool(auto_import)
    return resp


@router.get("/{job_id}", response_model=MenuImportJobResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def get_import_job_status(job_id: str, db: Session = Depends(get_db)):
    return _serialize_job_status(db, _get_job_or_404(db, job_id))


@router.get("/{job_id}/pdf")
def get_import_job_pdf(
    job_id: str,
    token: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    # Support token query parameter for embedded iframe/object PDF preview
    if not token:
        raise HTTPException(status_code=401, detail="Authentication token required.")
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if (payload.get("role") or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")

    job = _get_job_or_404(db, job_id)
    if not os.path.isfile(job.file_path):
        raise HTTPException(status_code=404, detail="Original PDF file is no longer available.")
    return FileResponse(
        path=job.file_path,
        media_type="application/pdf",
        filename=job.uploaded_file_name,
        headers={"Content-Disposition": f'inline; filename="{job.uploaded_file_name}"'},
    )


@router.get("/{job_id}/preview", response_model=MenuImportPreviewResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def get_import_job_preview(job_id: str, db: Session = Depends(get_db)):
    job = _get_job_or_404(db, job_id)
    stations = db.query(KitchenStation).filter(KitchenStation.is_active == True).all()
    station_by_code: Dict[str, KitchenStation] = {s.code.upper(): s for s in stations}
    default_station = next((s for s in stations if s.id == job.kitchen_station_id), None) if job.kitchen_station_id else None

    cats = (
        db.query(MenuImportCategory)
        .filter(
            MenuImportCategory.import_job_id == job_id,
            MenuImportCategory.is_deleted == False,
        )
        .order_by(MenuImportCategory.display_order)
        .all()
    )

    cat_responses: List[MenuImportCategoryResponse] = []
    high_cnt = med_cnt = low_cnt = missing_price_cnt = dup_cnt = unclassified_cnt = uncertain_cnt = total_items = classified_cnt = ready_cnt = 0

    for cat in cats:
        active_items = [i for i in cat.items if not i.is_deleted]
        serialized_items: List[MenuImportItemResponse] = []
        for item in active_items:
            total_items += 1
            if item.confidence >= 0.80:
                high_cnt += 1
            elif item.confidence >= 0.60:
                med_cnt += 1
            else:
                low_cnt += 1

            flags = item.validation_flags or []
            has_missing_price = item.price_paise is None or "missing_price" in flags
            if has_missing_price:
                missing_price_cnt += 1
            if item.duplicate_group_id or item.duplicate_of_item_id or "possible_duplicate" in flags or "existing_catalog_match" in flags:
                dup_cnt += 1
            is_unclass = cat.is_unclassified or "unclassified_category" in flags
            if is_unclass:
                unclassified_cnt += 1
            else:
                classified_cnt += 1

            if is_unclass or "uncertain_category" in flags or item.review_status == "needs_review":
                uncertain_cnt += 1

            if item.is_selected and not is_unclass and item.price_paise is not None and item.review_status != "approved":
                ready_cnt += 1

            serialized_items.append(
                _serialize_item(
                    item,
                    category_name=cat.category_name,
                    stations=stations,
                    station_by_code=station_by_code,
                    default_station=default_station,
                )
            )

        cat_responses.append(
            MenuImportCategoryResponse(
                id=cat.id,
                category_name=cat.category_name,
                confidence=cat.confidence,
                source_page=cat.source_page,
                display_order=cat.display_order,
                is_unclassified=cat.is_unclassified,
                duplicate_of_id=cat.duplicate_of_id,
                is_deleted=cat.is_deleted,
                items=serialized_items,
            )
        )

    pages = job.pages or []
    ocr_pages = sum(1 for p in pages if p.extraction_method in ("ocr", "hybrid"))
    completed_pages = sum(1 for p in pages if p.extraction_status == "completed")
    failed_pages_list = [p for p in pages if p.extraction_status == "failed"]
    failed_errors = [
        f"Page {p.page_number}: {p.error_message or 'Extraction failed'}"
        for p in failed_pages_list
    ]

    job_resp = _serialize_job_status(db, job)
    summary = MenuImportPreviewSummary(
        total_pages=job.total_pages or len(pages),
        processed_pages=completed_pages if pages else job.processed_pages,
        ocr_pages=ocr_pages,
        failed_pages=len(failed_pages_list),
        failed_page_errors=failed_errors,
        total_categories=len(cat_responses),
        total_items=total_items,
        classified_items=classified_cnt,
        ready_to_import_items=ready_cnt,
        high_confidence_items=high_cnt,
        medium_confidence_items=med_cnt,
        low_confidence_items=low_cnt,
        missing_price_items=missing_price_cnt,
        duplicate_flagged_items=dup_cnt,
        unclassified_items=unclassified_cnt,
        uncertain_items=uncertain_cnt,
        parser_engine=job_resp.parser_engine,
        fallback_reason=job_resp.fallback_reason,
    )

    return MenuImportPreviewResponse(job=job_resp, summary=summary, categories=cat_responses)


@router.put("/{job_id}/categories", response_model=MenuImportPreviewResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_import_categories(
    job_id: str,
    payload: CategoriesBatchUpdateRequest,
    db: Session = Depends(get_db),
):
    _get_job_or_404(db, job_id)
    max_order = (
        db.query(MenuImportCategory)
        .filter(MenuImportCategory.import_job_id == job_id)
        .count()
    )

    for del_id in payload.delete_category_ids:
        cat = (
            db.query(MenuImportCategory)
            .filter(MenuImportCategory.id == del_id, MenuImportCategory.import_job_id == job_id)
            .first()
        )
        if cat:
            cat.is_deleted = True
            for item in cat.items:
                item.is_deleted = True

    for entry in payload.categories:
        clean_name = entry.category_name.strip()
        if not clean_name:
            continue
        if entry.id:
            cat = (
                db.query(MenuImportCategory)
                .filter(MenuImportCategory.id == entry.id, MenuImportCategory.import_job_id == job_id)
                .first()
            )
            if not cat:
                raise HTTPException(status_code=404, detail=f"Category {entry.id} not found.")
            was_unclassified = cat.is_unclassified
            cat.category_name = clean_name
            cat.is_unclassified = False
            if was_unclassified:
                for it in cat.items:
                    it.validation_flags = [
                        f for f in (it.validation_flags or [])
                        if f not in ("unclassified_category", "uncertain_category")
                    ]
                    it.category_confidence = 1.0
                    has_issues = bool(it.validation_flags) or it.price_paise is None
                    if it.review_status not in ("approved", "merged"):
                        it.review_status = "needs_review" if has_issues else "pending"
                    it.is_selected = True
            if entry.display_order is not None:
                cat.display_order = entry.display_order
            if entry.is_deleted is not None:
                cat.is_deleted = entry.is_deleted
        else:
            max_order += 1
            cat = MenuImportCategory(
                import_job_id=job_id,
                category_name=clean_name,
                confidence=1.0,
                source_page=1,
                display_order=entry.display_order if entry.display_order is not None else max_order,
                is_unclassified=False,
            )
            db.add(cat)

    db.commit()
    return get_import_job_preview(job_id, db)


@router.post("/{job_id}/items", response_model=MenuImportItemResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def add_import_item(
    job_id: str,
    payload: MenuImportItemCreateRequest,
    db: Session = Depends(get_db),
):
    """Allow an administrator to add a missing menu item into the import preview before saving."""
    job = _get_job_or_404(db, job_id)
    cat = (
        db.query(MenuImportCategory)
        .filter(
            MenuImportCategory.id == payload.category_id,
            MenuImportCategory.import_job_id == job_id,
            MenuImportCategory.is_deleted == False,
        )
        .first()
    )
    if not cat:
        raise HTTPException(status_code=400, detail="Invalid category_id.")

    if payload.kitchen_station_id:
        station = db.query(KitchenStation).filter(KitchenStation.id == payload.kitchen_station_id).first()
        if not station:
            raise HTTPException(status_code=400, detail="Invalid kitchen_station_id.")

    clean_name = payload.item_name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Item name cannot be empty.")

    paise = int(round(payload.price * 100)) if payload.price is not None else None
    price_val = round(paise / 100.0, 2) if paise is not None else None
    flags: List[str] = []
    if paise is None:
        flags.append("missing_price")
    if cat.is_unclassified:
        flags.append("unclassified_category")

    item = MenuImportItem(
        import_job_id=job.id,
        category_id=cat.id,
        kitchen_station_id=payload.kitchen_station_id or job.kitchen_station_id,
        item_name=clean_name,
        description=(payload.description or "").strip() or None,
        price=price_val,
        price_paise=paise,
        confidence=1.0 if not flags else 0.70,
        name_confidence=1.0,
        price_confidence=1.0 if paise is not None else 0.0,
        category_confidence=1.0 if not cat.is_unclassified else 0.35,
        source_page=cat.source_page,
        review_status="needs_review" if flags else "pending",
        is_veg=payload.is_veg,
        spice_level=(payload.spice_level or "").strip() or None,
        serving_size=(payload.serving_size or "").strip() or None,
        item_code=(payload.item_code or "").strip() or None,
        validation_flags=flags,
        is_selected=payload.is_selected and not cat.is_unclassified,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    stations = db.query(KitchenStation).filter(KitchenStation.is_active == True).all()
    station_by_code = {s.code.upper(): s for s in stations}
    default_station = next((s for s in stations if s.id == job.kitchen_station_id), None) if job.kitchen_station_id else None
    return _serialize_item(item, category_name=cat.category_name, stations=stations, station_by_code=station_by_code, default_station=default_station)


@router.put("/{job_id}/items/{item_id}", response_model=MenuImportItemResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_import_item(
    job_id: str,
    item_id: str,
    payload: MenuImportItemUpdateRequest,
    db: Session = Depends(get_db),
):
    job = _get_job_or_404(db, job_id)
    item = (
        db.query(MenuImportItem)
        .filter(MenuImportItem.id == item_id, MenuImportItem.import_job_id == job_id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Import item not found.")

    if payload.merge_into_item_id:
        target = (
            db.query(MenuImportItem)
            .filter(
                MenuImportItem.id == payload.merge_into_item_id,
                MenuImportItem.import_job_id == job_id,
                MenuImportItem.is_deleted == False,
            )
            .first()
        )
        if not target or target.id == item.id:
            raise HTTPException(status_code=400, detail="Invalid merge target item.")
        if not target.description and item.description:
            target.description = item.description
        if target.price_paise is None and item.price_paise is not None:
            target.price = item.price
            target.price_paise = item.price_paise
        existing_var_names = {v.variant_name.lower() for v in target.variants}
        for v in item.variants:
            if v.variant_name.lower() not in existing_var_names:
                db.add(
                    MenuImportVariant(
                        import_item_id=target.id,
                        variant_name=v.variant_name,
                        price=v.price,
                        price_paise=v.price_paise,
                    )
                )
        item.is_deleted = True
        item.review_status = "merged"
        item.is_selected = False
        db.commit()
        db.refresh(target)
        return _serialize_item(target)

    if payload.category_id is not None:
        cat = (
            db.query(MenuImportCategory)
            .filter(
                MenuImportCategory.id == payload.category_id,
                MenuImportCategory.import_job_id == job_id,
                MenuImportCategory.is_deleted == False,
            )
            .first()
        )
        if not cat:
            raise HTTPException(status_code=400, detail="Invalid category_id.")
        item.category_id = cat.id
        if not cat.is_unclassified:
            item.validation_flags = [
                f for f in (item.validation_flags or [])
                if f not in ("unclassified_category", "uncertain_category")
            ]
            item.category_confidence = 1.0

    if payload.kitchen_station_id is not None:
        if payload.kitchen_station_id == "":
            item.kitchen_station_id = None
        else:
            station = db.query(KitchenStation).filter(KitchenStation.id == payload.kitchen_station_id).first()
            if not station:
                raise HTTPException(status_code=400, detail="Invalid kitchen_station_id.")
            item.kitchen_station_id = station.id

    if payload.item_name is not None:
        clean_name = payload.item_name.strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail="Item name cannot be empty.")
        item.item_name = clean_name
        item.name_confidence = 1.0

    if payload.description is not None:
        item.description = payload.description.strip() or None

    if payload.price is not None:
        paise = int(round(payload.price * 100))
        item.price = round(paise / 100.0, 2)
        item.price_paise = paise
        item.price_confidence = 1.0
        item.validation_flags = [f for f in (item.validation_flags or []) if f != "missing_price"]

    if payload.clear_is_veg:
        item.is_veg = None
    elif payload.is_veg is not None:
        item.is_veg = payload.is_veg
    if payload.spice_level is not None:
        item.spice_level = payload.spice_level.strip() or None
    if payload.serving_size is not None:
        item.serving_size = payload.serving_size.strip() or None
    if payload.item_code is not None:
        item.item_code = payload.item_code.strip() or None
    if payload.is_selected is not None:
        item.is_selected = payload.is_selected
    if payload.is_deleted is not None:
        item.is_deleted = payload.is_deleted

    if payload.variants is not None:
        db.query(MenuImportVariant).filter(MenuImportVariant.import_item_id == item.id).delete()
        for v in payload.variants:
            v_paise = v.price_paise if v.price_paise is not None else int(round(v.price * 100))
            db.add(
                MenuImportVariant(
                    import_item_id=item.id,
                    variant_name=v.variant_name.strip(),
                    price=round(v_paise / 100.0, 2),
                    price_paise=v_paise,
                )
            )
        if payload.variants and item.price_paise is None:
            first_paise = (
                payload.variants[0].price_paise
                if payload.variants[0].price_paise is not None
                else int(round(payload.variants[0].price * 100))
            )
            item.price_paise = first_paise
            item.price = round(first_paise / 100.0, 2)
            item.price_confidence = 1.0
            item.validation_flags = [f for f in (item.validation_flags or []) if f != "missing_price"]

    if payload.review_status is not None:
        item.review_status = payload.review_status
    elif item.review_status not in ("approved", "merged"):
        has_issues = bool(item.validation_flags) or item.price_paise is None or (item.category and item.category.is_unclassified)
        item.review_status = "needs_review" if has_issues else "pending"

    db.commit()
    db.refresh(item)
    stations = db.query(KitchenStation).filter(KitchenStation.is_active == True).all()
    station_by_code = {s.code.upper(): s for s in stations}
    default_station = next((s for s in stations if s.id == job.kitchen_station_id), None) if job.kitchen_station_id else None
    return _serialize_item(item, stations=stations, station_by_code=station_by_code, default_station=default_station)


@router.post("/{job_id}/approve", dependencies=[Depends(RequireRoles(["admin"]))])
async def approve_import_job(
    job_id: str,
    payload: MenuImportApproveRequest,
    db: Session = Depends(get_db),
):
    job = _get_job_or_404(db, job_id)
    if job.processing_status in ("pending", "processing"):
        raise HTTPException(status_code=400, detail="Import job is still processing.")

    stations = db.query(KitchenStation).filter(KitchenStation.is_active == True).all()
    if not stations:
        raise HTTPException(status_code=400, detail="No active kitchen stations configured.")

    station_by_code: Dict[str, KitchenStation] = {s.code.upper(): s for s in stations}
    chosen_station_id = payload.kitchen_station_id or job.kitchen_station_id
    default_station = next((s for s in stations if s.id == chosen_station_id), None) if chosen_station_id else None
    if chosen_station_id and not default_station:
        raise HTTPException(status_code=400, detail="Invalid kitchen_station_id.")

    tax_rate = float(payload.tax_rate_percent if payload.tax_rate_percent is not None else job.tax_rate_percent)

    base_query = db.query(MenuImportItem).join(MenuImportCategory).filter(
        MenuImportItem.import_job_id == job_id,
        MenuImportItem.is_deleted == False,
        MenuImportCategory.is_deleted == False,
        MenuImportItem.review_status != "approved",
    )
    unclassified_skipped = 0
    missing_price_skipped = 0

    if payload.item_ids:
        items_to_approve = base_query.filter(MenuImportItem.id.in_(payload.item_ids)).all()
        unclass_requested = [i.item_name for i in items_to_approve if i.category and i.category.is_unclassified]
        if unclass_requested:
            raise HTTPException(
                status_code=400,
                detail=f"Assign a category before approving unclassified items: {', '.join(unclass_requested[:5])}",
            )
    elif payload.approve_all_valid:
        all_candidates = base_query.all()
        unclassified_skipped = sum(1 for i in all_candidates if i.category and i.category.is_unclassified)
        missing_price_skipped = sum(
            1 for i in all_candidates
            if not (i.category and i.category.is_unclassified) and (i.price_paise is None or i.price_paise < 0)
        )
        items_to_approve = [
            i for i in all_candidates
            if not (i.category and i.category.is_unclassified) and i.price_paise is not None and i.price_paise >= 0
        ]
    else:
        selected_items = base_query.filter(MenuImportItem.is_selected == True).all()
        unclass_selected = [i.item_name for i in selected_items if i.category and i.category.is_unclassified]
        if unclass_selected:
            raise HTTPException(
                status_code=400,
                detail=f"Assign a category before approving unclassified items: {', '.join(unclass_selected[:5])}",
            )
        items_to_approve = selected_items

    if not items_to_approve:
        raise HTTPException(status_code=400, detail="No valid items selected for approval.")

    # Validate prices before mutating production tables
    missing_price_names = [i.item_name for i in items_to_approve if i.price_paise is None or i.price_paise < 0]
    if missing_price_names:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot approve items without a valid price: {', '.join(missing_price_names[:5])}",
        )

    try:
        save_stats = persist_import_items_to_catalog(
            db=db,
            job=job,
            items_to_approve=items_to_approve,
            chosen_station_id=chosen_station_id,
            tax_rate_percent=tax_rate,
        )
        categories_created = save_stats["categories_created"]
        items_created = save_stats["items_created"]
        items_skipped = save_stats["items_skipped"]

        remaining_pending = (
            db.query(MenuImportItem)
            .filter(
                MenuImportItem.import_job_id == job_id,
                MenuImportItem.is_deleted == False,
                MenuImportItem.review_status != "approved",
            )
            .count()
        )
        if remaining_pending == 0:
            job.processing_status = "approved"
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to save approved menu items: {exc}")

    pages = job.pages or []
    ocr_pages = sum(1 for p in pages if p.extraction_method in ("ocr", "hybrid"))
    completed_pages = sum(1 for p in pages if p.extraction_status == "completed")
    failed_pages = sum(1 for p in pages if p.extraction_status == "failed")

    await manager.broadcast("MENU_UPDATED", {"action": "pdf_import_approved", "items_created": items_created})
    return {
        "message": f"Approved and saved {items_created} dish(es) and {categories_created} new categor(y/ies).",
        "categories_created": categories_created,
        "items_created": items_created,
        "items_skipped": items_skipped,
        "unclassified_skipped": unclassified_skipped,
        "missing_price_skipped": missing_price_skipped,
        "total_pages": job.total_pages or len(pages),
        "processed_pages": completed_pages if pages else job.processed_pages,
        "ocr_pages": ocr_pages,
        "failed_pages": failed_pages,
        "job_status": job.processing_status,
    }


@router.post("/{job_id}/reject", dependencies=[Depends(RequireRoles(["admin"]))])
def reject_import_job(job_id: str, db: Session = Depends(get_db)):
    job = _get_job_or_404(db, job_id)
    job.processing_status = "rejected"
    db.commit()
    return {"message": "Menu import job rejected.", "job_id": job.id, "status": job.processing_status}


@router.post("/{job_id}/retry", response_model=MenuImportJobResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def retry_import_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    failed_only: bool = Query(True),
    auto_import: bool = Query(False),
    db: Session = Depends(get_db),
):
    job = _get_job_or_404(db, job_id)
    if not os.path.isfile(job.file_path):
        raise HTTPException(status_code=404, detail="Original PDF file not found for retry.")
    completed_cnt = sum(1 for p in (job.pages or []) if p.extraction_status == "completed") if failed_only else 0
    job.processing_status = "pending"
    job.processed_pages = completed_cnt
    job.error_message = None
    db.commit()
    db.refresh(job)
    background_tasks.add_task(_run_job_in_background, job.id, failed_only, auto_import)
    resp = _serialize_job_status(db, job)
    resp.auto_imported = bool(auto_import)
    return resp
