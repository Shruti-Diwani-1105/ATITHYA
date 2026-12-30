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
