import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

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
    MenuImportItemResponse,
    MenuImportItemUpdateRequest,
    MenuImportJobResponse,
    MenuImportPreviewResponse,
    MenuImportPreviewSummary,
    MenuImportVariantSchema,
)
from backend.app.services.menu_import.pdf_validator import PDFValidationError, validate_pdf_bytes
from backend.app.services.menu_import.pipeline import process_menu_import_job
from backend.app.services.menu_pdf_parser import infer_station_code
from backend.app.sockets.connection_manager import manager

router = APIRouter(prefix="/menu-import", tags=["Menu PDF Import"])


def _run_job_in_background(job_id: str) -> None:
    db = SessionLocal()
    try:
        process_menu_import_job(db, job_id)
    finally:
        db.close()


def _get_job_or_404(db: Session, job_id: str) -> MenuImportJob:
    job = db.query(MenuImportJob).filter(MenuImportJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Menu import job not found.")
    return job


def _serialize_item(item: MenuImportItem, category_name: Optional[str] = None) -> MenuImportItemResponse:
    return MenuImportItemResponse(
        id=item.id,
        category_id=item.category_id,
        category_name=category_name or (item.category.category_name if item.category else None),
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

    background_tasks.add_task(_run_job_in_background, job.id)
    return job


@router.get("/{job_id}", response_model=MenuImportJobResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def get_import_job_status(job_id: str, db: Session = Depends(get_db)):
    return _get_job_or_404(db, job_id)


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
    high_cnt = med_cnt = low_cnt = missing_price_cnt = dup_cnt = unclassified_cnt = total_items = 0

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
            if item.price_paise is None or "missing_price" in flags:
                missing_price_cnt += 1
            if item.duplicate_group_id or "possible_duplicate" in flags:
                dup_cnt += 1
            if cat.is_unclassified or "unclassified_category" in flags:
                unclassified_cnt += 1

            serialized_items.append(_serialize_item(item, category_name=cat.category_name))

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

    summary = MenuImportPreviewSummary(
        total_categories=len(cat_responses),
        total_items=total_items,
        high_confidence_items=high_cnt,
        medium_confidence_items=med_cnt,
        low_confidence_items=low_cnt,
        missing_price_items=missing_price_cnt,
        duplicate_flagged_items=dup_cnt,
        unclassified_items=unclassified_cnt,
    )

    return MenuImportPreviewResponse(job=job, summary=summary, categories=cat_responses)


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
            cat.category_name = clean_name
            cat.is_unclassified = False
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


@router.put("/{job_id}/items/{item_id}", response_model=MenuImportItemResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_import_item(
    job_id: str,
    item_id: str,
    payload: MenuImportItemUpdateRequest,
    db: Session = Depends(get_db),
):
    _get_job_or_404(db, job_id)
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
        flags = [f for f in (item.validation_flags or []) if f != "unclassified_category"]
        item.validation_flags = flags
        if not cat.is_unclassified:
            item.category_confidence = 1.0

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

    if payload.is_veg is not None:
        item.is_veg = payload.is_veg
    if payload.spice_level is not None:
        item.spice_level = payload.spice_level.strip() or None
    if payload.serving_size is not None:
        item.serving_size = payload.serving_size.strip() or None
    if payload.item_code is not None:
        item.item_code = payload.item_code.strip() or None
    if payload.review_status is not None:
        item.review_status = payload.review_status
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

    db.commit()
    db.refresh(item)
    return _serialize_item(item)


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

    query = db.query(MenuImportItem).filter(
        MenuImportItem.import_job_id == job_id,
        MenuImportItem.is_deleted == False,
        MenuImportItem.review_status != "approved",
    )
    if payload.item_ids:
        query = query.filter(MenuImportItem.id.in_(payload.item_ids))
    elif payload.approve_all_valid:
        query = query.filter(MenuImportItem.price_paise.isnot(None))
    else:
        query = query.filter(MenuImportItem.is_selected == True)

    items_to_approve = query.all()
    if not items_to_approve:
        raise HTTPException(status_code=400, detail="No valid items selected for approval.")

    # Validate prices before mutating production tables
    missing_price_names = [i.item_name for i in items_to_approve if i.price_paise is None or i.price_paise < 0]
    if missing_price_names:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot approve items without a valid price: {', '.join(missing_price_names[:5])}",
        )

    existing_cats = {c.name.strip().lower(): c for c in db.query(FoodCategory).all()}
    next_display_order = max((c.display_order for c in existing_cats.values()), default=0) + 1
    existing_codes = {m.code.upper() for m in db.query(MenuItem.code).all()}
    existing_pairs = {
        (m.category_id, m.name.strip().lower())
        for m in db.query(MenuItem.category_id, MenuItem.name).all()
    }

    categories_created = 0
    items_created = 0
    items_skipped = 0
    code_seq = 1

    try:
        for imp_item in items_to_approve:
            cat_name = (imp_item.category.category_name if imp_item.category else "Unclassified Items").strip()
            cat_key = cat_name.lower()
            prod_cat = existing_cats.get(cat_key)
            if not prod_cat:
                prod_cat = FoodCategory(
                    name=cat_name,
                    display_order=next_display_order,
                    is_active=True,
                )
                db.add(prod_cat)
                db.flush()
                existing_cats[cat_key] = prod_cat
                next_display_order += 1
                categories_created += 1

            pair_key = (prod_cat.id, imp_item.item_name.strip().lower())
            if pair_key in existing_pairs:
                imp_item.review_status = "approved"
                items_skipped += 1
                continue

            station = default_station
            if not station:
                inferred_code = infer_station_code(prod_cat.name, imp_item.item_name)
                station = station_by_code.get(inferred_code) or station_by_code.get("MAIN") or stations[0]

            candidate_code = (imp_item.item_code or "").strip().upper()
            if not candidate_code or candidate_code in existing_codes:
                while True:
                    candidate_code = f"PDF-{code_seq:03d}"
                    code_seq += 1
                    if candidate_code not in existing_codes:
                        break
            existing_codes.add(candidate_code)

            prod_item = MenuItem(
                category_id=prod_cat.id,
                kitchen_station_id=station.id,
                name=imp_item.item_name.strip(),
                code=candidate_code,
                description=imp_item.description,
                base_price_paise=int(imp_item.price_paise),
                tax_rate_percent=tax_rate,
                is_veg=True if imp_item.is_veg is None else bool(imp_item.is_veg),
                is_available=True,
            )
            db.add(prod_item)
            db.flush()

            for imp_var in imp_item.variants:
                db.add(
                    MenuVariant(
                        menu_item_id=prod_item.id,
                        variant_name=imp_var.variant_name,
                        price_paise=int(imp_var.price_paise),
                    )
                )

            existing_pairs.add(pair_key)
            imp_item.review_status = "approved"
            imp_item.approved_menu_item_id = prod_item.id
            items_created += 1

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
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to save approved menu items: {exc}")

    await manager.broadcast("MENU_UPDATED", {"action": "pdf_import_approved", "items_created": items_created})
    return {
        "message": f"Approved and saved {items_created} dish(es) and {categories_created} new categor(y/ies).",
        "categories_created": categories_created,
        "items_created": items_created,
        "items_skipped": items_skipped,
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
    db: Session = Depends(get_db),
):
    job = _get_job_or_404(db, job_id)
    if not os.path.isfile(job.file_path):
        raise HTTPException(status_code=404, detail="Original PDF file not found for retry.")
    job.processing_status = "pending"
    job.processed_pages = 0
    job.error_message = None
    db.commit()
    db.refresh(job)
    background_tasks.add_task(_run_job_in_background, job.id)
    return job
