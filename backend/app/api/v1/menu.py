from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from backend.app.services.menu_import.duplicate_detector import normalize_menu_text
from backend.app.services.menu_pdf_parser import (
    extract_menu_items_from_pdf,
    generate_unique_menu_code,
    infer_station_code,
    resolve_kitchen_station,
)
from sqlalchemy import and_, func
from sqlalchemy.orm import Session
from backend.app.database.session import get_db
from backend.app.models.restaurant import FoodCategory, MenuItem, MenuVariant, OrderItem
from backend.app.models.kitchen import KitchenStation
from backend.app.schemas.restaurant import (
    FoodCategoryCreate, FoodCategoryMergeRequest, FoodCategoryResponse, FoodCategoryUpdate,
    MenuItemCreate, MenuItemUpdate, MenuItemResponse
)
from backend.app.api.deps import RequireRoles
from backend.app.sockets.connection_manager import manager

router = APIRouter(prefix="/menu", tags=["Menu & Food Catalog"])


def _serialize_menu_item(item: MenuItem) -> MenuItemResponse:
    return MenuItemResponse(
        id=item.id,
        category_id=item.category_id,
        kitchen_station_id=item.kitchen_station_id,
        name=item.name,
        code=item.code,
        description=item.description,
        base_price_paise=item.base_price_paise,
        tax_rate_percent=item.tax_rate_percent,
        is_veg=item.is_veg,
        image_url=item.image_url,
        is_available=item.is_available,
        category_name=item.category.name if item.category else None,
        kitchen_station_name=item.kitchen_station.name if item.kitchen_station else None,
        variants=[
            {"id": v.id, "variant_name": v.variant_name, "price_paise": v.price_paise}
            for v in item.variants
        ],
        disease_tags=[
            {
                "disease_id": rule.disease_id,
                "disease_name": rule.disease.name,
                "rule_type": rule.rule_type,
                "notes": rule.notes,
            }
            for rule in (item.disease_rules or [])
            if rule.disease is not None
        ],
    )

@router.get("/categories", response_model=List[FoodCategoryResponse])
def get_categories(
    non_empty_only: bool = False,
    available_only: bool = False,
    db: Session = Depends(get_db),
):
    valid_item_conditions = [
        MenuItem.category_id == FoodCategory.id,
        MenuItem.name.isnot(None),
        func.length(func.trim(MenuItem.name)) > 0,
        MenuItem.base_price_paise >= 0,
    ]
    if available_only:
        valid_item_conditions.append(MenuItem.is_available == True)

    item_count_expr = func.count(MenuItem.id).label("item_count")
    query = (
        db.query(FoodCategory, item_count_expr)
        .outerjoin(MenuItem, and_(*valid_item_conditions))
        .group_by(FoodCategory.id)
    )
    if non_empty_only:
        query = query.filter(FoodCategory.is_active == True).having(item_count_expr > 0)

    rows = query.order_by(FoodCategory.display_order, FoodCategory.name).all()
    return [
        FoodCategoryResponse(
            id=cat.id,
            name=cat.name,
            display_order=cat.display_order,
            icon=cat.icon,
            is_active=cat.is_active,
            item_count=int(cnt or 0),
        )
        for cat, cnt in rows
    ]

@router.post("/categories", response_model=FoodCategoryResponse, dependencies=[Depends(RequireRoles(["admin"]))])
async def create_category(payload: FoodCategoryCreate, db: Session = Depends(get_db)):
    existing = db.query(FoodCategory).filter(FoodCategory.name == payload.name).first()
    if existing:
        raise HTTPException(status_code=400, detail="Category name already exists")
    cat = FoodCategory(**payload.model_dump())
    db.add(cat)
    db.commit()
    db.refresh(cat)
    await manager.broadcast("MENU_UPDATED", {"action": "category_created", "category_id": cat.id})
    return cat


@router.delete("/categories/{category_id}", dependencies=[Depends(RequireRoles(["admin"]))])
async def delete_category(category_id: str, force: bool = False, db: Session = Depends(get_db)):
    cat = db.query(FoodCategory).filter(FoodCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")

    items = db.query(MenuItem).filter(MenuItem.category_id == category_id).all()
    if items:
        if not force:
            raise HTTPException(
                status_code=400,
                detail=f"Category '{cat.name}' has {len(items)} dish(es). Remove or reassign them first, or use force delete.",
            )
        item_ids = [i.id for i in items]
        db.query(OrderItem).filter(OrderItem.menu_item_id.in_(item_ids)).update(
            {OrderItem.menu_item_id: None}, synchronize_session=False
        )
        for item in items:
            db.delete(item)

    cat_name = cat.name
    db.delete(cat)
    db.commit()
    await manager.broadcast("MENU_UPDATED", {"action": "category_deleted", "category_id": category_id})
    return {"message": f"Category '{cat_name}' deleted."}


@router.put("/categories/{category_id}", response_model=FoodCategoryResponse, dependencies=[Depends(RequireRoles(["admin"]))])
async def update_category(category_id: str, payload: FoodCategoryUpdate, db: Session = Depends(get_db)):
    cat = db.query(FoodCategory).filter(FoodCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        clean_name = data["name"].strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail="Category name cannot be empty")
        dup = (
            db.query(FoodCategory)
            .filter(FoodCategory.id != category_id)
            .all()
        )
        if any(c.name.strip().lower() == clean_name.lower() for c in dup):
            raise HTTPException(status_code=400, detail=f"Category '{clean_name}' already exists")
        cat.name = clean_name
    if "display_order" in data and data["display_order"] is not None:
        cat.display_order = data["display_order"]
    if "icon" in data:
        cat.icon = data["icon"]
    if "is_active" in data and data["is_active"] is not None:
        cat.is_active = data["is_active"]
    db.commit()
    db.refresh(cat)
    await manager.broadcast("MENU_UPDATED", {"action": "category_updated", "category_id": cat.id})
    return cat


@router.post("/categories/{category_id}/merge", dependencies=[Depends(RequireRoles(["admin"]))])
async def merge_category_into_target(
    category_id: str,
    payload: FoodCategoryMergeRequest,
    db: Session = Depends(get_db),
):
    """Safely move all dishes from a misclassified/duplicate category into a target category and delete the source."""
    source = db.query(FoodCategory).filter(FoodCategory.id == category_id).first()
    if not source:
        raise HTTPException(status_code=404, detail="Source category not found")
    target = db.query(FoodCategory).filter(FoodCategory.id == payload.target_category_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target category not found")
    if source.id == target.id:
        raise HTTPException(status_code=400, detail="Source and target categories must be different")

    source_items = db.query(MenuItem).filter(MenuItem.category_id == source.id).all()
    for item in source_items:
        item.category_id = target.id

    source_name = source.name
    db.flush()
    db.delete(source)
    db.commit()
    await manager.broadcast("MENU_UPDATED", {"action": "category_merged", "source_category_id": category_id, "target_category_id": target.id})
    return {
        "message": f"Moved {len(source_items)} dish(es) from '{source_name}' to '{target.name}' and removed '{source_name}'.",
        "moved_items": len(source_items),
        "deleted_category_id": category_id,
        "target_category_id": target.id,
    }

@router.get("/items", response_model=List[MenuItemResponse])
def list_menu_items(
    category_id: Optional[str] = None,
    veg_only: Optional[bool] = None,
    available_only: Optional[bool] = None,
    search: Optional[str] = None,
    db: Session = Depends(get_db)
):
    query = db.query(MenuItem)
    if category_id:
        query = query.filter(MenuItem.category_id == category_id)
    if veg_only is not None and veg_only:
        query = query.filter(MenuItem.is_veg == True)
    if available_only is not None and available_only:
        query = query.filter(MenuItem.is_available == True)
    if search:
        query = query.filter(MenuItem.name.ilike(f"%{search}%"))

    items = query.order_by(MenuItem.name).all()
    return [_serialize_menu_item(item) for item in items]

@router.post("/items", response_model=MenuItemResponse, dependencies=[Depends(RequireRoles(["admin"]))])
async def create_menu_item(payload: MenuItemCreate, db: Session = Depends(get_db)):
    existing = db.query(MenuItem).filter(MenuItem.code == payload.code).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Item code {payload.code} already exists")

    if not db.query(FoodCategory).filter(FoodCategory.id == payload.category_id).first():
        raise HTTPException(status_code=400, detail="Invalid category_id")
    if not db.query(KitchenStation).filter(KitchenStation.id == payload.kitchen_station_id).first():
        raise HTTPException(status_code=400, detail="Invalid kitchen_station_id")

    item_dict = payload.model_dump(exclude={"variants"})
    item = MenuItem(**item_dict)
    db.add(item)
    db.flush()

    for v in payload.variants:
        variant = MenuVariant(menu_item_id=item.id, variant_name=v.variant_name, price_paise=v.price_paise)
        db.add(variant)

    db.commit()
    db.refresh(item)
    await manager.broadcast("MENU_UPDATED", {"action": "item_created", "item_id": item.id})
    return _serialize_menu_item(item)

@router.put("/items/{item_id}", response_model=MenuItemResponse, dependencies=[Depends(RequireRoles(["admin"]))])
async def update_menu_item(item_id: str, payload: MenuItemUpdate, db: Session = Depends(get_db)):
    item = db.query(MenuItem).filter(MenuItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Menu item not found")

    update_data = payload.model_dump(exclude_unset=True)
    if "code" in update_data and update_data["code"] != item.code:
        dup = db.query(MenuItem).filter(MenuItem.code == update_data["code"]).first()
        if dup:
            raise HTTPException(status_code=400, detail=f"Item code {update_data['code']} already exists")
    if "category_id" in update_data:
        if not db.query(FoodCategory).filter(FoodCategory.id == update_data["category_id"]).first():
            raise HTTPException(status_code=400, detail="Invalid category_id")
    if "kitchen_station_id" in update_data:
        if not db.query(KitchenStation).filter(KitchenStation.id == update_data["kitchen_station_id"]).first():
            raise HTTPException(status_code=400, detail="Invalid kitchen_station_id")

    for key, value in update_data.items():
        setattr(item, key, value)

    db.commit()
    db.refresh(item)
    await manager.broadcast("MENU_UPDATED", {"action": "item_updated", "item_id": item.id})
    return _serialize_menu_item(item)

@router.delete("/items", dependencies=[Depends(RequireRoles(["admin"]))])
async def delete_all_menu_items(db: Session = Depends(get_db)):
    """Delete all menu items from the catalog, preserving historical order totals."""
    items = db.query(MenuItem).all()
    count = len(items)
    if count == 0:
        return {"message": "No menu items to delete.", "deleted_count": 0}
    db.query(OrderItem).filter(OrderItem.menu_item_id.isnot(None)).update(
        {OrderItem.menu_item_id: None}, synchronize_session=False
    )
    for item in items:
        db.delete(item)
    db.commit()
    await manager.broadcast("MENU_UPDATED", {"action": "all_items_deleted", "deleted_count": count})
    return {"message": f"Deleted {count} menu item(s).", "deleted_count": count}


@router.delete("/items/{item_id}", dependencies=[Depends(RequireRoles(["admin"]))])
async def delete_menu_item(item_id: str, db: Session = Depends(get_db)):
    item = db.query(MenuItem).filter(MenuItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Menu item not found")

    db.query(OrderItem).filter(OrderItem.menu_item_id == item_id).update(
        {OrderItem.menu_item_id: None}, synchronize_session=False
    )
    db.delete(item)
    db.commit()
    await manager.broadcast("MENU_UPDATED", {"action": "item_deleted", "item_id": item_id})
    return {"message": f"{item.name} deleted from menu"}

@router.patch("/items/{item_id}/availability", dependencies=[Depends(RequireRoles(["admin", "chef"]))])
async def toggle_availability(item_id: str, is_available: bool, db: Session = Depends(get_db)):
    item = db.query(MenuItem).filter(MenuItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    item.is_available = is_available
    db.commit()
    await manager.broadcast("MENU_UPDATED", {"action": "availability_toggled", "item_id": item.id, "is_available": is_available})
    return {"message": f"{item.name} availability set to {is_available}"}


@router.post("/import-pdf", dependencies=[Depends(RequireRoles(["admin"]))])
async def import_menu_from_pdf(
    file: UploadFile = File(...),
    kitchen_station_id: Optional[str] = Form(None),
    tax_rate_percent: float = Form(5.0),
    db: Session = Depends(get_db),
):
    """Parse any uploaded restaurant menu PDF (text or scanned/image) and create categories and dishes."""
    filename = (file.filename or "menu.pdf").strip()
    if not filename.lower().endswith(".pdf") and file.content_type != "application/pdf":
        raise HTTPException(status_code=400, detail="Please upload a valid PDF file.")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded PDF file is empty.")

    try:
        from backend.app.services.menu_import.pipeline import extract_menu_from_pdf_bytes
        extraction = extract_menu_from_pdf_bytes(raw_bytes, filename=filename, content_type=file.content_type)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read PDF file: {exc}")

    all_priced_items = [
        item
        for cat in extraction.categories
        for item in cat.items
        if item.price_paise is not None and item.price_paise > 0
    ]
    parsed_items = [item for item in all_priced_items if not item.is_unclassified]
    unclassified_skipped = len(all_priced_items) - len(parsed_items)

    if not all_priced_items:
        raise HTTPException(
            status_code=400,
            detail="No menu items with prices could be extracted from this PDF.",
        )
    if not parsed_items:
        raise HTTPException(
            status_code=400,
            detail="Items were extracted without confident categories. Please use the Menu PDF Import preview workflow to review and assign categories.",
        )

    stations = db.query(KitchenStation).filter(KitchenStation.is_active == True).all()
    if not stations:
        raise HTTPException(status_code=400, detail="No active kitchen stations configured.")

    station_by_code: Dict[str, KitchenStation] = {s.code.upper(): s for s in stations}
    default_station = next((s for s in stations if s.id == kitchen_station_id), None) if kitchen_station_id else None
    if kitchen_station_id and not default_station:
        raise HTTPException(status_code=400, detail="Invalid kitchen_station_id")

    existing_cats = {normalize_menu_text(c.name): c for c in db.query(FoodCategory).all()}
    next_display_order = max((c.display_order for c in existing_cats.values()), default=0) + 1
    existing_codes = {m.code.upper() for m in db.query(MenuItem.code).all()}
    existing_pairs = {
        (m.category_id, normalize_menu_text(m.name))
        for m in db.query(MenuItem.category_id, MenuItem.name).all()
    }

    categories_created = 0
    items_created = 0
    items_skipped = 0
    created_category_names: List[str] = []
    created_item_names: List[str] = []
    code_seq = 1

    for ext_item in parsed_items:
        cat_name = ext_item.category_name.strip()[:100]
        dish_name = ext_item.name.strip()[:150]
        price_paise = int(ext_item.price_paise)
        is_veg = True if ext_item.is_veg is None else bool(ext_item.is_veg)

        cat_key = normalize_menu_text(cat_name)
        cat = existing_cats.get(cat_key)
        if not cat:
            cat = FoodCategory(
                name=cat_name,
                display_order=next_display_order,
                is_active=True,
            )
            db.add(cat)
            db.flush()
            existing_cats[cat_key] = cat
            next_display_order += 1
            categories_created += 1
            created_category_names.append(cat.name)

        pair_key = (cat.id, normalize_menu_text(dish_name))
        if pair_key in existing_pairs:
            items_skipped += 1
            continue

        station = resolve_kitchen_station(
            None,
            default_station,
            cat.name,
            dish_name,
            stations,
            station_by_code,
        )
        candidate_code, code_seq = generate_unique_menu_code(ext_item.item_code, existing_codes, code_seq)

        item = MenuItem(
            category_id=cat.id,
            kitchen_station_id=station.id,
            name=dish_name,
            code=candidate_code,
            description=ext_item.description,
            base_price_paise=price_paise,
            tax_rate_percent=float(tax_rate_percent),
            is_veg=is_veg,
            is_available=True,
        )
        db.add(item)
        db.flush()

        for v in ext_item.variants:
            db.add(
                MenuVariant(
                    menu_item_id=item.id,
                    variant_name=v.variant_name,
                    price_paise=int(v.price_paise),
                )
            )

        existing_pairs.add(pair_key)
        items_created += 1
        created_item_names.append(item.name)

    db.commit()
    await manager.broadcast("MENU_UPDATED", {"action": "pdf_imported", "items_created": items_created})

    return {
        "message": f"Imported {items_created} dishes and {categories_created} new categories from {filename}.",
        "categories_created": categories_created,
        "items_created": items_created,
        "items_skipped": items_skipped,
        "unclassified_skipped": unclassified_skipped,
        "created_categories": created_category_names,
        "created_items": created_item_names,
    }
