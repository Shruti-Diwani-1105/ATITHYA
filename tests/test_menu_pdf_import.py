import io
from reportlab.pdfgen import canvas
from tests.conftest import get_auth_token


def _build_sample_menu_pdf_bytes() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 780
    lines = [
        "Tandoor Specials",
        "Paneer Malai Tikka ........ 340",
        "Chicken Seekh Kabab - 420.00",
        "Cold Drinks",
        "Mango Lassi   140",
    ]
    for line in lines:
        c.drawString(50, y, line)
        y -= 24
    c.save()
    return buf.getvalue()


def test_admin_can_import_menu_pdf_and_non_admin_is_forbidden(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_token = get_auth_token(client, "admin", "admin123")

    pdf_bytes = _build_sample_menu_pdf_bytes()

    # Non-admin forbidden
    forbidden_res = client.post(
        "/api/v1/menu/import-pdf",
        files={"file": ("menu.pdf", pdf_bytes, "application/pdf")},
        headers={"Authorization": f"Bearer {waiter_token}"},
    )
    assert forbidden_res.status_code == 403

    # Admin imports PDF
    res = client.post(
        "/api/v1/menu/import-pdf",
        files={"file": ("menu.pdf", pdf_bytes, "application/pdf")},
        data={"tax_rate_percent": "5"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["categories_created"] == 2
    assert body["items_created"] == 3
    assert body["items_skipped"] == 0

    cats = {c["name"]: c for c in client.get("/api/v1/menu/categories").json()}
    assert "Tandoor Specials" in cats
    assert "Cold Drinks" in cats

    items = {i["name"]: i for i in client.get("/api/v1/menu/items").json()}
    assert items["Paneer Malai Tikka"]["base_price_paise"] == 34000
    assert items["Paneer Malai Tikka"]["is_veg"] is True
    assert items["Chicken Seekh Kabab"]["base_price_paise"] == 42000
    assert items["Chicken Seekh Kabab"]["is_veg"] is False
    assert items["Mango Lassi"]["base_price_paise"] == 14000

    # Re-uploading same PDF skips duplicates
    res2 = client.post(
        "/api/v1/menu/import-pdf",
        files={"file": ("menu.pdf", pdf_bytes, "application/pdf")},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert res2.status_code == 200
    assert res2.json()["items_created"] == 0
    assert res2.json()["items_skipped"] == 3


def test_import_menu_pdf_supports_multiline_and_two_column_layouts(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(50, 760, "South Indian")
    c.drawString(50, 735, "Masala Dosa")
    c.drawString(50, 715, "Rs. 180")
    c.drawString(50, 680, "Idli Sambar   120")
    c.drawString(320, 680, "Filter Coffee   60")
    c.save()

    res = client.post(
        "/api/v1/menu/import-pdf",
        files={"file": ("south.pdf", buf.getvalue(), "application/pdf")},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert res.status_code == 200, res.text
    items = {i["name"]: i for i in client.get("/api/v1/menu/items").json()}
    assert items["Masala Dosa"]["base_price_paise"] == 18000
    assert items["Idli Sambar"]["base_price_paise"] == 12000
    assert items["Filter Coffee"]["base_price_paise"] == 6000


def test_import_image_only_scanned_pdf_via_ocr(client):
    from PIL import Image, ImageDraw, ImageFont

    admin_token = get_auth_token(client, "admin", "admin123")
    img = Image.new("RGB", (900, 400), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 28)
    except Exception:
        font = ImageFont.load_default()

    draw.text((40, 40), "Chinese Corner", fill="black", font=font)
    draw.text((40, 100), "Veg Manchurian   240", fill="black", font=font)
    draw.text((40, 160), "Hakka Noodles   210", fill="black", font=font)

    pdf_buf = io.BytesIO()
    img.save(pdf_buf, format="PDF")

    res = client.post(
        "/api/v1/menu/import-pdf",
        files={"file": ("scanned_menu.pdf", pdf_buf.getvalue(), "application/pdf")},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["items_created"] >= 2
    items = {i["name"]: i for i in client.get("/api/v1/menu/items").json()}
    assert items["Veg Manchurian"]["base_price_paise"] == 24000
    assert items["Hakka Noodles"]["base_price_paise"] == 21000


def test_admin_can_delete_food_category_and_non_admin_is_forbidden(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_token = get_auth_token(client, "admin", "admin123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}

    # Create an empty category and delete it
    c_res = client.post("/api/v1/menu/categories", json={"name": "Temp Empty Cat", "display_order": 99}, headers=admin_headers)
    assert c_res.status_code == 200
    cat_id = c_res.json()["id"]

    assert client.delete(f"/api/v1/menu/categories/{cat_id}", headers=waiter_headers).status_code == 403
    del_res = client.delete(f"/api/v1/menu/categories/{cat_id}", headers=admin_headers)
    assert del_res.status_code == 200

    # Non-empty category requires force=true
    cats = {c["name"]: c for c in client.get("/api/v1/menu/categories").json()}
    chinese_cat_id = cats["Chinese Corner"]["id"]
    assert client.delete(f"/api/v1/menu/categories/{chinese_cat_id}", headers=admin_headers).status_code == 400
    assert client.delete(f"/api/v1/menu/categories/{chinese_cat_id}?force=true", headers=admin_headers).status_code == 200


def test_admin_can_delete_menu_item_with_order_history_and_delete_all(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}

    items = client.get("/api/v1/menu/items").json()
    assert len(items) >= 2
    target_item = items[0]
    tables = client.get("/api/v1/tables/").json()
    free_table = next(t for t in tables if t["status"] == "available")

    # Place an order referencing target_item
    ord_res = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "items": [{"menu_item_id": target_item["id"], "quantity": 1}],
        },
        headers=waiter_headers,
    )
    assert ord_res.status_code == 200

    # Admin can still delete target_item even though it has order history
    del_res = client.delete(f"/api/v1/menu/items/{target_item['id']}", headers=admin_headers)
    assert del_res.status_code == 200, del_res.text

    # Non-admin cannot delete all items
    assert client.delete("/api/v1/menu/items", headers=waiter_headers).status_code == 403

    # Admin can delete all remaining items
    del_all_res = client.delete("/api/v1/menu/items", headers=admin_headers)
    assert del_all_res.status_code == 200
    assert client.get("/api/v1/menu/items").json() == []


def test_import_menu_pdf_unfamiliar_categories_keyword_dishes_and_variants(client):
    from reportlab.lib.pagesizes import A4

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 790, "Charcoal & Oven")
    c.setFont("Helvetica", 11)
    c.drawString(50, 765, "Paneer Tikka   240")
    c.drawString(50, 745, "Dal Makhani   260")
    c.drawString(50, 725, "Aloo Chaat   120")

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 680, "Tea & Coffee House")
    c.setFont("Helvetica", 11)
    c.drawString(50, 655, "Filter Coffee   70")
    c.drawString(50, 635, "Masala Tea   50")
    c.drawString(50, 615, "Cold Coffee   Regular 100 / Large 150")
    c.save()

    res = client.post(
        "/api/v1/menu/import-pdf",
        files={"file": ("unfamiliar_menu.pdf", buf.getvalue(), "application/pdf")},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["items_created"] == 6

    cats = {cat["name"]: cat for cat in client.get("/api/v1/menu/categories").json()}
    assert "Charcoal & Oven" in cats
    assert "Tea & Coffee House" in cats
    for dish_word_name in ("Paneer Tikka", "Dal Makhani", "Aloo Chaat", "Filter Coffee", "Masala Tea", "Cold Coffee"):
        assert dish_word_name not in cats

    items = {it["name"]: it for it in client.get("/api/v1/menu/items").json()}
    assert items["Paneer Tikka"]["category_name"] == "Charcoal & Oven"
    assert items["Dal Makhani"]["category_name"] == "Charcoal & Oven"
    assert items["Aloo Chaat"]["category_name"] == "Charcoal & Oven"
    assert items["Filter Coffee"]["category_name"] == "Tea & Coffee House"
    assert items["Masala Tea"]["category_name"] == "Tea & Coffee House"
    assert items["Cold Coffee"]["category_name"] == "Tea & Coffee House"
    assert len(items["Cold Coffee"]["variants"]) == 2


def test_staged_import_preview_flags_missing_prices_and_uncertain_items_for_admin_review(client):
    from reportlab.lib.pagesizes import A4

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 11)
    c.drawString(50, 790, "Paneer Tikka   220")
    c.drawString(50, 770, "Aloo Chaat")
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 730, "Chef Hearth")
    c.setFont("Helvetica", 11)
    c.drawString(50, 705, "Dal Makhani")
    c.drawString(50, 685, "Jeera Rice   160")
    c.save()

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("review_menu.pdf", buf.getvalue(), "application/pdf")},
        headers=headers,
    )
    assert up.status_code == 200, up.text
    job_id = up.json()["id"]

    prev = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    assert prev["summary"]["unclassified_items"] == 2
    assert prev["summary"]["missing_price_items"] == 2

    by_cat = {cat["category_name"]: cat for cat in prev["categories"]}
    assert "Unclassified Items" in by_cat
    assert "Chef Hearth" in by_cat
    unclass_items = {it["item_name"]: it for it in by_cat["Unclassified Items"]["items"]}
    assert unclass_items["Paneer Tikka"]["review_status"] == "needs_review"
    assert unclass_items["Aloo Chaat"]["review_status"] == "needs_review"
    assert "missing_price" in unclass_items["Aloo Chaat"]["validation_flags"]

    hearth_items = {it["item_name"]: it for it in by_cat["Chef Hearth"]["items"]}
    assert hearth_items["Dal Makhani"]["review_status"] == "needs_review"
    assert "missing_price" in hearth_items["Dal Makhani"]["validation_flags"]

    # Admin updates missing price & category before approving
    dal_id = hearth_items["Dal Makhani"]["id"]
    upd_res = client.put(
        f"/api/v1/menu-import/{job_id}/items/{dal_id}",
        json={"price": 250.0},
        headers=headers,
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["price"] == 250.0
    assert "missing_price" not in upd_res.json()["validation_flags"]

    aloo_id = unclass_items["Aloo Chaat"]["id"]
    chef_cat_id = by_cat["Chef Hearth"]["id"]
    upd_aloo = client.put(
        f"/api/v1/menu-import/{job_id}/items/{aloo_id}",
        json={"category_id": chef_cat_id, "price": 130.0, "is_selected": True},
        headers=headers,
    )
    assert upd_aloo.status_code == 200
    assert "unclassified_category" not in upd_aloo.json()["validation_flags"]

    app_res = client.post(
        f"/api/v1/menu-import/{job_id}/approve",
        json={"item_ids": [dal_id, aloo_id]},
        headers=headers,
    )
    assert app_res.status_code == 200, app_res.text
    assert app_res.json()["items_created"] == 2

    # Clean up items created by the new test so module state remains clean
    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200


def test_complete_staged_workflow_catalog_mapping_non_veg_visibility_and_category_merge(client):
    from reportlab.lib.pagesizes import A4
    from backend.app.database.init_db import init_db
    from backend.app.database.session import SessionLocal

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # 1. Create a manual category & manual non-veg item and verify init_db preserves them
    manual_cat = client.post(
        "/api/v1/menu/categories",
        json={"name": "Chef Manual Selection", "display_order": 50},
        headers=headers,
    ).json()
    stations = client.get("/api/v1/kitchen/stations").json()
    main_station = next((s for s in stations if s["code"] == "MAIN"), stations[0])
    bev_station = next((s for s in stations if s["code"] == "BEV"), stations[0])

    manual_item = client.post(
        "/api/v1/menu/items",
        json={
            "category_id": manual_cat["id"],
            "kitchen_station_id": main_station["id"],
            "name": "Grilled Chicken Skewers",
            "code": "MAN-NV-01",
            "description": "Manually added non-veg dish",
            "base_price_paise": 35000,
            "tax_rate_percent": 5.0,
            "is_veg": False,
            "is_available": True,
        },
        headers=headers,
    )
    assert manual_item.status_code == 200, manual_item.text

    db = SessionLocal()
    try:
        init_db(db)
    finally:
        db.close()

    catalog_after_init = {i["code"]: i for i in client.get("/api/v1/menu/items").json()}
    assert "MAN-NV-01" in catalog_after_init
    assert catalog_after_init["MAN-NV-01"]["is_veg"] is False

    # 2. Upload a universal multi-page PDF with veg, non-veg, variants, missing price, and unclassified items
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 11)
    c.drawString(50, 790, "Ambiguous Starter   175")
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 750, "Woodfired & Grill")
    c.setFont("Helvetica", 11)
    c.drawString(50, 725, "Paneer Tikka   240")
    c.drawString(50, 705, "Smoked Chicken Wings   320")
    c.drawString(50, 685, "Seasonal Herb Risotto")
    c.showPage()
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 790, "Zero Proof Bar")
    c.setFont("Helvetica", 11)
    c.drawString(50, 765, "Cold Coffee   Regular 100 / Large 150")
    c.drawString(50, 745, "Spiced Hibiscus Cooler   140")
    c.save()

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("universal_menu.pdf", buf.getvalue(), "application/pdf")},
        data={"tax_rate_percent": "5"},
        headers=headers,
    )
    assert up.status_code == 200, up.text
    job_id = up.json()["id"]

    # 3. Inspect full Preview & Summary report
    prev = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    summary = prev["summary"]
    assert summary["total_pages"] == 2
    assert summary["processed_pages"] == 2
    assert summary["ocr_pages"] == 0
    assert summary["failed_pages"] == 0
    assert summary["total_items"] == 6
    assert summary["unclassified_items"] == 1
    assert summary["missing_price_items"] == 1

    by_cat = {cat["category_name"]: cat for cat in prev["categories"]}
    assert "Unclassified Items" in by_cat
    assert "Woodfired & Grill" in by_cat
    assert "Zero Proof Bar" in by_cat

    grill_items = {it["item_name"]: it for it in by_cat["Woodfired & Grill"]["items"]}
    assert grill_items["Paneer Tikka"]["is_veg"] is True
    assert grill_items["Smoked Chicken Wings"]["is_veg"] is False
    # Ambiguous beverage name without veg/non-veg marker remains unconfirmed (None) for admin review
    bar_items = {it["item_name"]: it for it in by_cat["Zero Proof Bar"]["items"]}
    assert bar_items["Spiced Hibiscus Cooler"]["is_veg"] is None

    # 4. Approve valid items does NOT create an "Unclassified Items" production category
    app1 = client.post(
        f"/api/v1/menu-import/{job_id}/approve",
        json={"approve_all_valid": True},
        headers=headers,
    )
    assert app1.status_code == 200, app1.text
    rep1 = app1.json()
    assert rep1["items_created"] == 4  # Paneer Tikka, Smoked Chicken Wings, Cold Coffee, Spiced Hibiscus Cooler
    assert rep1["unclassified_skipped"] == 1
    assert rep1["missing_price_skipped"] == 1
    assert rep1["total_pages"] == 2

    prod_cats = {cat["name"]: cat for cat in client.get("/api/v1/menu/categories").json()}
    assert "Unclassified Items" not in prod_cats
    assert "Woodfired & Grill" in prod_cats
    assert "Zero Proof Bar" in prod_cats
    for dish_name in ("Paneer Tikka", "Smoked Chicken Wings", "Cold Coffee", "Spiced Hibiscus Cooler", "Ambiguous Starter"):
        assert dish_name not in prod_cats

    # 5. Admin resolves unclassified item, fixes missing price, adds a missing item, and approves remaining
    amb_item = by_cat["Unclassified Items"]["items"][0]
    risotto_item = grill_items["Seasonal Herb Risotto"]
    assert client.put(
        f"/api/v1/menu-import/{job_id}/items/{amb_item['id']}",
        json={"category_id": by_cat["Woodfired & Grill"]["id"], "is_selected": True, "is_veg": True},
        headers=headers,
    ).status_code == 200
    assert client.put(
        f"/api/v1/menu-import/{job_id}/items/{risotto_item['id']}",
        json={"price": 340.0, "is_selected": True},
        headers=headers,
    ).status_code == 200
    added = client.post(
        f"/api/v1/menu-import/{job_id}/items",
        json={
            "category_id": by_cat["Zero Proof Bar"]["id"],
            "kitchen_station_id": bev_station["id"],
            "item_name": "Fresh Mint Fizz",
            "description": "Added manually in preview",
            "price": 110.0,
            "is_veg": True,
        },
        headers=headers,
    )
    assert added.status_code == 200
    added_id = added.json()["id"]

    app2 = client.post(
        f"/api/v1/menu-import/{job_id}/approve",
        json={"item_ids": [amb_item["id"], risotto_item["id"], added_id]},
        headers=headers,
    )
    assert app2.status_code == 200, app2.text
    assert app2.json()["items_created"] == 3

    # 6. Verify Menu Catalog structure, unique codes, non-veg visibility, and safe category rename/merge
    all_items = client.get("/api/v1/menu/items").json()
    codes = [it["code"] for it in all_items]
    assert len(codes) == len(set(codes))  # Zero duplicate item codes
    by_name = {it["name"]: it for it in all_items}
    assert by_name["Grilled Chicken Skewers"]["is_veg"] is False
    assert by_name["Smoked Chicken Wings"]["is_veg"] is False
    assert by_name["Smoked Chicken Wings"]["category_name"] == "Woodfired & Grill"
    assert by_name["Fresh Mint Fizz"]["kitchen_station_name"] == bev_station["name"]
    assert by_name["Cold Coffee"]["kitchen_station_name"] == bev_station["name"]
    assert len(by_name["Cold Coffee"]["variants"]) == 2

    # Rename & merge category safely (simulating fixing a previously misclassified category)
    wrong_cat = client.post(
        "/api/v1/menu/categories",
        json={"name": "Misclassified Temp Cat", "display_order": 95},
        headers=headers,
    ).json()
    ren_res = client.put(
        f"/api/v1/menu/categories/{wrong_cat['id']}",
        json={"name": "Renamed Temp Cat"},
        headers=headers,
    )
    assert ren_res.status_code == 200
    assert ren_res.json()["name"] == "Renamed Temp Cat"

    # Move Ambiguous Starter into Renamed Temp Cat, then merge Renamed Temp Cat into Woodfired & Grill
    assert client.put(
        f"/api/v1/menu/items/{by_name['Ambiguous Starter']['id']}",
        json={"category_id": wrong_cat["id"]},
        headers=headers,
    ).status_code == 200
    merge_res = client.post(
        f"/api/v1/menu/categories/{wrong_cat['id']}/merge",
        json={"target_category_id": prod_cats["Woodfired & Grill"]["id"]},
        headers=headers,
    )
    assert merge_res.status_code == 200
    assert merge_res.json()["moved_items"] == 1
    post_merge_cats = {cat["name"] for cat in client.get("/api/v1/menu/categories").json()}
    assert "Renamed Temp Cat" not in post_merge_cats
    post_merge_items = {it["name"]: it for it in client.get("/api/v1/menu/items").json()}
    assert post_merge_items["Ambiguous Starter"]["category_name"] == "Woodfired & Grill"

    # Clean up test items
    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200


def test_partial_page_failure_preserves_completed_pages_and_retry_failed_only(client, monkeypatch):
    from reportlab.lib.pagesizes import A4
    from backend.app.services.menu_import import pipeline as imp_pipeline

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Build a 3-page digital menu PDF
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 780, "Morning Classics")
    c.setFont("Helvetica", 11)
    c.drawString(50, 750, "Masala Omelette   140")
    c.showPage()

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 780, "Midday Grills")
    c.setFont("Helvetica", 11)
    c.drawString(50, 750, "Smoked Paneer Skewers   280")
    c.showPage()

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 780, "Evening Desserts")
    c.setFont("Helvetica", 11)
    c.drawString(50, 750, "Gulab Jamun   120")
    c.save()
    pdf_bytes = buf.getvalue()

    real_digital = imp_pipeline.extract_digital_page
    extracted_calls_initial = []
    extracted_calls_retry = []
    fail_page_2 = {"active": True}

    def _wrapped_digital(fitz_page, plumber_page=None, page_number=1, plumber_page_provider=None):
        if fail_page_2["active"]:
            extracted_calls_initial.append(page_number)
            if page_number == 2:
                raise RuntimeError("Simulated page 2 failure")
        else:
            extracted_calls_retry.append(page_number)
        return real_digital(
            fitz_page,
            plumber_page=plumber_page,
            page_number=page_number,
            plumber_page_provider=plumber_page_provider,
        )

    monkeypatch.setattr(imp_pipeline, "extract_digital_page", _wrapped_digital)

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("partial_3p.pdf", pdf_bytes, "application/pdf")},
        headers=headers,
    )
    assert up.status_code == 200, up.text
    job_id = up.json()["id"]

    status_res = client.get(f"/api/v1/menu-import/{job_id}", headers=headers)
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["processing_status"] == "partially_completed"
    assert status_body["total_pages"] == 3
    assert status_body["completed_pages"] == 2
    assert status_body["failed_pages"] == 1
    assert status_body["digital_pages"] == 2
    assert status_body["items_extracted_so_far"] == 2
    assert sorted(extracted_calls_initial) == [1, 2, 3]

    prev1 = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    assert prev1["summary"]["failed_pages"] == 1
    assert any("Page 2" in err for err in prev1["summary"]["failed_page_errors"])
    items1 = {it["item_name"] for cat in prev1["categories"] for it in cat["items"]}
    assert items1 == {"Masala Omelette", "Gulab Jamun"}

    # Recover page 2 and retry ONLY failed pages
    fail_page_2["active"] = False
    retry_res = client.post(f"/api/v1/menu-import/{job_id}/retry?failed_only=true", headers=headers)
    assert retry_res.status_code == 200, retry_res.text

    # Pages 1 and 3 were loaded from cache cleanly; ONLY Page 2 was re-extracted
    assert extracted_calls_retry == [2]

    status2 = client.get(f"/api/v1/menu-import/{job_id}", headers=headers).json()
    assert status2["processing_status"] == "ready_for_review"
    assert status2["completed_pages"] == 3
    assert status2["failed_pages"] == 0
    assert status2["items_extracted_so_far"] == 3

    prev2 = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    assert prev2["summary"]["failed_pages"] == 0
    items2 = {it["item_name"] for cat in prev2["categories"] for it in cat["items"]}
    assert items2 == {"Masala Omelette", "Smoked Paneer Skewers", "Gulab Jamun"}


def test_direct_auto_import_saves_valid_items_and_isolates_unresolved_for_review(client):
    from reportlab.lib.pagesizes import A4

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}
    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200

    # Seed one manual category + dish so existing_catalog_match duplicate handling is exercised
    stations = client.get("/api/v1/kitchen/stations").json()
    main_station = next(s for s in stations if s["code"] == "MAIN")
    bev_station = next(s for s in stations if s["code"] == "BEV")

    manual_cat = client.post(
        "/api/v1/menu/categories",
        json={"name": "Garden Plates", "display_order": 5},
        headers=headers,
    ).json()
    client.post(
        "/api/v1/menu/items",
        json={
            "category_id": manual_cat["id"],
            "kitchen_station_id": main_station["id"],
            "name": "House Green Salad",
            "code": "MAN-SAL-01",
            "base_price_paise": 18000,
            "tax_rate_percent": 5.0,
            "is_veg": True,
            "is_available": True,
        },
        headers=headers,
    )

    # Multi-page PDF with valid dishes, variants, descriptions, plus 1 unclassified item, 1 missing-price item, and 1 catalog duplicate
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    # Page 1: Unclassified heading-less item at top, then valid categories & dishes
    c.setFont("Helvetica", 11)
    c.drawString(50, 800, "Chef Mystery Roll")
    c.drawString(480, 800, "260")

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 760, "STARTERS & CHAATS")
    c.setFont("Helvetica", 11)
    c.drawString(50, 735, "Aloo Chaat")
    c.drawString(480, 735, "210")
    c.drawString(50, 715, "Samosa ki Chaat")
    c.drawString(480, 715, "280")
    c.drawString(50, 695, "Papdi Chaat")
    c.drawString(480, 695, "255")
    c.drawString(50, 675, "Paneer Tikka (Tawa)")
    c.drawString(480, 675, "395")

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 635, "HOT BREWS")
    c.setFont("Helvetica", 11)
    c.drawString(50, 610, "Filter Coffee")
    c.drawString(480, 610, "110")
    c.drawString(50, 590, "Spiced Masala Tea")
    c.drawString(480, 590, "70")
    c.showPage()

    # Page 2: Variants + missing-price unresolved item + existing duplicate
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 790, "Artisanal Mains")
    c.setFont("Helvetica", 11)
    c.drawString(50, 765, "Truffle Dal Bowl   Regular 340 / Jumbo 460")
    c.drawString(50, 748, "Slow simmered lentils finished with herb butter")
    c.drawString(50, 725, "Tasting Plate")

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 685, "Garden Plates")
    c.setFont("Helvetica", 11)
    c.drawString(50, 660, "House Green Salad   180")
    c.save()

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("direct_menu.pdf", buf.getvalue(), "application/pdf")},
        data={"tax_rate_percent": "5", "auto_import": "true"},
        headers=headers,
    )
    assert up.status_code == 200, up.text
    job_id = up.json()["id"]

    job_status = client.get(f"/api/v1/menu-import/{job_id}", headers=headers).json()
    assert job_status["auto_imported"] is True
    assert job_status["total_pages"] == 2
    assert job_status["completed_pages"] == 2
    assert job_status["failed_pages"] == 0
    assert job_status["saved_items_count"] == 7
    assert job_status["categories_created_count"] == 3
    assert job_status["missing_price_count"] == 1
    assert job_status["needs_category_count"] == 1
    assert job_status["possible_duplicate_count"] == 1
    assert job_status["unresolved_items_count"] == 3
    assert job_status["processing_status"] == "ready_for_review"

    # Production Category dropdown contains ONLY genuine categories (never food items or Unclassified Items)
    prod_cats = {cat["name"]: cat for cat in client.get("/api/v1/menu/categories").json()}
    assert "Starters & Chaats" in prod_cats
    assert "Hot Brews" in prod_cats
    assert "Artisanal Mains" in prod_cats
    assert "Garden Plates" in prod_cats
    for bad_cat in ("Unclassified Items", "Aloo Chaat", "Samosa ki Chaat", "Papdi Chaat", "Paneer Tikka (Tawa)", "Filter Coffee"):
        assert bad_cat not in prod_cats

    # Production Menu Catalog contains the 7 auto-saved items + 1 pre-existing item, never category headings or unresolved items
    prod_items = {it["name"]: it for it in client.get("/api/v1/menu/items").json()}
    assert "STARTERS & CHAATS" not in prod_items
    assert "HOT BREWS" not in prod_items
    assert "Tasting Plate" not in prod_items
    assert "Chef Mystery Roll" not in prod_items

    assert prod_items["Aloo Chaat"]["category_name"] == "Starters & Chaats"
    assert prod_items["Aloo Chaat"]["base_price_paise"] == 21000
    assert prod_items["Aloo Chaat"]["kitchen_station_id"] == main_station["id"]
    assert prod_items["Samosa ki Chaat"]["category_name"] == "Starters & Chaats"
    assert prod_items["Samosa ki Chaat"]["kitchen_station_id"] == main_station["id"]
    assert prod_items["Papdi Chaat"]["category_name"] == "Starters & Chaats"
    assert prod_items["Paneer Tikka (Tawa)"]["category_name"] == "Starters & Chaats"
    assert prod_items["Filter Coffee"]["kitchen_station_id"] == bev_station["id"]
    assert prod_items["Spiced Masala Tea"]["kitchen_station_id"] == bev_station["id"]

    truffle = prod_items["Truffle Dal Bowl"]
    assert truffle["category_name"] == "Artisanal Mains"
    assert truffle["description"] == "Slow simmered lentils finished with herb butter"
    assert [(v["variant_name"], v["price_paise"]) for v in truffle["variants"]] == [
        ("Regular", 34000),
        ("Jumbo", 46000),
    ]
    all_codes = [it["code"] for it in prod_items.values()]
    assert len(all_codes) == len(set(all_codes))

    # Optional unresolved items workflow fixes Tasting Plate and approves it separately
    prev = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    mains_imp_cat = next(c for c in prev["categories"] if c["category_name"] == "Artisanal Mains")
    tasting_imp = next(i for i in mains_imp_cat["items"] if i["item_name"] == "Tasting Plate")
    assert tasting_imp["review_status"] == "needs_review"

    upd = client.put(
        f"/api/v1/menu-import/{job_id}/items/{tasting_imp['id']}",
        json={"price": 450.0},
        headers=headers,
    )
    assert upd.status_code == 200
    app_res = client.post(
        f"/api/v1/menu-import/{job_id}/approve",
        json={"item_ids": [tasting_imp["id"]]},
        headers=headers,
    )
    assert app_res.status_code == 200
    assert app_res.json()["items_created"] == 1
    assert "Tasting Plate" in {it["name"] for it in client.get("/api/v1/menu/items").json()}

    # Clean up test items & categories
    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200
    for c_name in ("Starters & Chaats", "Hot Brews", "Artisanal Mains", "Garden Plates"):
        cid = prod_cats[c_name]["id"]
        client.delete(f"/api/v1/menu/categories/{cid}?force=true", headers=headers)

    # Fully clean PDF with auto_import=True marks job directly 'approved' with 0 unresolved items
    clean_buf = io.BytesIO()
    cc = canvas.Canvas(clean_buf, pagesize=A4)
    cc.setFont("Helvetica-Bold", 15)
    cc.drawString(50, 780, "Bistro Signatures")
    cc.setFont("Helvetica", 11)
    cc.drawString(50, 750, "Smoked Tomato Veloute   195")
    cc.save()

    clean_up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("clean_direct.pdf", clean_buf.getvalue(), "application/pdf")},
        data={"tax_rate_percent": "5", "auto_import": "true"},
        headers=headers,
    )
    assert clean_up.status_code == 200
    clean_job = client.get(f"/api/v1/menu-import/{clean_up.json()['id']}", headers=headers).json()
    assert clean_job["processing_status"] == "approved"
    assert clean_job["saved_items_count"] == 1
    assert clean_job["unresolved_items_count"] == 0
    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200
    bistro = next((c for c in client.get("/api/v1/menu/categories").json() if c["name"] == "Bistro Signatures"), None)
    if bistro:
        client.delete(f"/api/v1/menu/categories/{bistro['id']}?force=true", headers=headers)


def test_category_dropdown_non_empty_only_and_preserves_unused_and_orders(client):
    from reportlab.lib.pagesizes import A4

    admin_token = get_auth_token(client, "admin", "admin123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}

    # Clear all menu items while keeping default/manual categories untouched
    assert client.delete("/api/v1/menu/items", headers=admin_headers).status_code == 200

    # 1. Default empty category (e.g. "Main Course") & unused manually created category
    manual_empty = client.post(
        "/api/v1/menu/categories",
        json={"name": "Unused Manual Cat", "display_order": 88, "is_active": True},
        headers=admin_headers,
    )
    assert manual_empty.status_code == 200, manual_empty.text
    manual_empty_id = manual_empty.json()["id"]

    all_cats = {c["name"]: c for c in client.get("/api/v1/menu/categories").json()}
    dropdown_cats = client.get("/api/v1/menu/categories?non_empty_only=true").json()
    assert "Main Course" in all_cats
    assert all_cats["Main Course"]["item_count"] == 0
    assert "Unused Manual Cat" in all_cats
    assert all_cats["Unused Manual Cat"]["item_count"] == 0
    assert dropdown_cats == []  # Zero empty categories in dropdown filter

    # 2. Create a manual category containing a dish, place a historical order, then delete the dish
    manual_with_dish = client.post(
        "/api/v1/menu/categories",
        json={"name": "Temp Dish Cat", "display_order": 89, "is_active": True},
        headers=admin_headers,
    ).json()
    stations = client.get("/api/v1/kitchen/stations").json()
    main_station = next(s for s in stations if s["code"] == "MAIN")

    created_dish = client.post(
        "/api/v1/menu/items",
        json={
            "category_id": manual_with_dish["id"],
            "kitchen_station_id": main_station["id"],
            "name": "Seasonal Bowl",
            "code": "DROP-01",
            "base_price_paise": 22000,
            "tax_rate_percent": 5.0,
            "is_veg": True,
            "is_available": True,
        },
        headers=admin_headers,
    ).json()

    dropdown_after_add = {c["name"]: c for c in client.get("/api/v1/menu/categories?non_empty_only=true").json()}
    assert set(dropdown_after_add.keys()) == {"Temp Dish Cat"}
    assert dropdown_after_add["Temp Dish Cat"]["item_count"] == 1

    tables = client.get("/api/v1/tables/").json()
    free_table = next(t for t in tables if t["status"] == "available")
    ord_res = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "items": [{"menu_item_id": created_dish["id"], "quantity": 1}],
        },
        headers=waiter_headers,
    )
    assert ord_res.status_code == 200, ord_res.text
    order_id = ord_res.json()["id"]

    # Delete the dish -> category still preserved for Manage Categories, omitted from catalog dropdown, order preserved
    assert client.delete(f"/api/v1/menu/items/{created_dish['id']}", headers=admin_headers).status_code == 200
    orders_list = client.get("/api/v1/orders/", headers=admin_headers).json()
    preserved_ord = next(o for o in orders_list if o["id"] == order_id)
    assert preserved_ord["items"][0]["menu_item_id"] is None
    assert client.patch(
        f"/api/v1/orders/{order_id}/status",
        json={"status": "cancelled", "cancellation_reason": "test cleanup"},
        headers=admin_headers,
    ).status_code in (200, 400, 404, 405, 422)
    all_after_del = {c["name"]: c for c in client.get("/api/v1/menu/categories").json()}
    assert "Temp Dish Cat" in all_after_del
    assert all_after_del["Temp Dish Cat"]["item_count"] == 0
    assert client.get("/api/v1/menu/categories?non_empty_only=true").json() == []

    # 3. PDF-imported category automatically appears in dropdown with accurate counts & stock filtering
    buf = io.BytesIO()
    cc = canvas.Canvas(buf, pagesize=A4)
    cc.setFont("Helvetica-Bold", 15)
    cc.drawString(50, 790, "Harvest Bowls")
    cc.setFont("Helvetica", 11)
    cc.drawString(50, 765, "Quinoa Harvest Bowl   290")
    cc.drawString(50, 745, "Millet Khichdi Bowl   240")
    cc.setFont("Helvetica-Bold", 15)
    cc.drawString(50, 700, "Artisan Teas")
    cc.setFont("Helvetica", 11)
    cc.drawString(50, 675, "Oolong Reserve   140")
    cc.save()

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("dropdown_import.pdf", buf.getvalue(), "application/pdf")},
        data={"tax_rate_percent": "5", "auto_import": "true"},
        headers=admin_headers,
    )
    assert up.status_code == 200, up.text

    dropdown_after_pdf = {c["name"]: c for c in client.get("/api/v1/menu/categories?non_empty_only=true").json()}
    assert set(dropdown_after_pdf.keys()) == {"Harvest Bowls", "Artisan Teas"}
    assert dropdown_after_pdf["Harvest Bowls"]["item_count"] == 2
    assert dropdown_after_pdf["Artisan Teas"]["item_count"] == 1
    assert "Main Course" not in dropdown_after_pdf
    assert "Unused Manual Cat" not in dropdown_after_pdf

    # Out-of-stock dish still appears in admin catalog dropdown (non_empty_only=true) but hides when available_only=true
    oolong = next(i for i in client.get("/api/v1/menu/items").json() if i["name"] == "Oolong Reserve")
    assert client.patch(
        f"/api/v1/menu/items/{oolong['id']}/availability?is_available=false",
        headers=admin_headers,
    ).status_code == 200
    assert "Artisan Teas" in {c["name"] for c in client.get("/api/v1/menu/categories?non_empty_only=true").json()}
    assert "Artisan Teas" not in {c["name"] for c in client.get("/api/v1/menu/categories?non_empty_only=true&available_only=true").json()}

    # Clean up test items & temporary manual/imported categories, and re-seed sample catalog for subsequent modules
    from backend.app.database.init_db import init_db
    from backend.app.database.session import SessionLocal
    from backend.app.models.restaurant import Table

    assert client.delete("/api/v1/menu/items", headers=admin_headers).status_code == 200
    for cname in ("Unused Manual Cat", "Temp Dish Cat", "Harvest Bowls", "Artisan Teas"):
        cid = next((c["id"] for c in client.get("/api/v1/menu/categories").json() if c["name"] == cname), None)
        if cid:
            client.delete(f"/api/v1/menu/categories/{cid}?force=true", headers=admin_headers)
    db = SessionLocal()
    try:
        tbl = db.query(Table).filter(Table.id == free_table["id"]).first()
        if tbl:
            tbl.status = "available"
            db.commit()
        init_db(db)
    finally:
        db.close()
