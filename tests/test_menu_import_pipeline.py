import io
import json
from pathlib import Path

import fitz
import pytest

from backend.app.services.menu_import.duplicate_detector import normalize_menu_text
from backend.app.services.menu_import.pipeline import extract_menu_from_pdf_bytes
from tests.conftest import get_auth_token

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "menu_pdfs"


def _load_fixture(name: str):
    pdf_bytes = (FIXTURES_DIR / f"{name}.pdf").read_bytes()
    expected = json.loads((FIXTURES_DIR / f"{name}.expected.json").read_text(encoding="utf-8"))
    return pdf_bytes, expected


def _evaluate_against_expected(pdf_bytes: bytes, expected: dict):
    result = extract_menu_from_pdf_bytes(pdf_bytes, filename="fixture.pdf")
    actual_by_cat = {normalize_menu_text(c.name): c for c in result.categories}
    actual_items = []
    for c in result.categories:
        for item in c.items:
            actual_items.append((normalize_menu_text(c.name), item))

    exp_cats = expected.get("categories", [])
    matched_cats = 0
    matched_items = 0
    matched_prices = 0
    matched_assoc = 0
    total_exp_items = 0

    for exp_cat in exp_cats:
        exp_cat_norm = normalize_menu_text(exp_cat["name"])
        if exp_cat_norm in actual_by_cat:
            matched_cats += 1
        for exp_item in exp_cat["items"]:
            total_exp_items += 1
            exp_name_norm = normalize_menu_text(exp_item["name"])
            found = next(
                ((c_norm, it) for c_norm, it in actual_items if normalize_menu_text(it.name) == exp_name_norm),
                None,
            )
            if found:
                matched_items += 1
                c_norm, it = found
                if c_norm == exp_cat_norm:
                    matched_assoc += 1
                if exp_item.get("missing_price"):
                    if it.price_rupees is None and "missing_price" in it.validation_flags:
                        matched_prices += 1
                elif "variants" in exp_item:
                    actual_vars = {v.variant_name.lower(): v.price_rupees for v in it.variants}
                    if all(actual_vars.get(v["variant_name"].lower()) == v["price"] for v in exp_item["variants"]):
                        matched_prices += 1
                elif it.price_rupees == exp_item.get("price"):
                    matched_prices += 1

    cat_acc = matched_cats / max(1, len(exp_cats))
    item_recall = matched_items / max(1, total_exp_items)
    item_prec = matched_items / max(1, len(actual_items))
    price_acc = matched_prices / max(1, total_exp_items)
    assoc_acc = matched_assoc / max(1, total_exp_items)
    return {
        "result": result,
        "cat_acc": cat_acc,
        "item_recall": item_recall,
        "item_prec": item_prec,
        "price_acc": price_acc,
        "assoc_acc": assoc_acc,
    }


@pytest.mark.parametrize(
    "fixture_name",
    [
        "01_single_column_indian",
        "02_two_column_menu",
        "03_three_column_menu",
        "04_descriptions_and_missing_prices",
        "05_variants_menu",
        "06_table_based_menu",
        "07_scanned_menu",
    ],
)
def test_fixture_extraction_accuracy(fixture_name: str):
    pdf_bytes, expected = _load_fixture(fixture_name)
    metrics = _evaluate_against_expected(pdf_bytes, expected)

    assert metrics["cat_acc"] == 1.0, f"{fixture_name} category accuracy: {metrics['cat_acc']}"
    assert metrics["item_recall"] == 1.0, f"{fixture_name} item recall: {metrics['item_recall']}"
    assert metrics["item_prec"] == 1.0, f"{fixture_name} item precision: {metrics['item_prec']}"
    assert metrics["price_acc"] == 1.0, f"{fixture_name} price accuracy: {metrics['price_acc']}"
    assert metrics["assoc_acc"] == 1.0, f"{fixture_name} category-item assoc: {metrics['assoc_acc']}"


def test_04_descriptions_not_merged_with_names():
    pdf_bytes, _ = _load_fixture("04_descriptions_and_missing_prices")
    result = extract_menu_from_pdf_bytes(pdf_bytes)
    items = {i.name: i for c in result.categories for i in c.items}
    assert "Fresh paneer" in (items["PANEER TIKKA"].description or "")
    assert "Slow-cooked" in (items["DAL TADKA"].description or "")
    assert items["Chef Special Thali"].price_rupees is None
    assert "missing_price" in items["Chef Special Thali"].validation_flags


def test_08_multipage_mixed_hybrid_and_duplicate_detection():
    pdf_bytes, expected = _load_fixture("08_multipage_mixed_hybrid")
    result = extract_menu_from_pdf_bytes(pdf_bytes)

    assert result.total_pages == 3
    assert result.pages[0].extraction_method == "digital"
    assert result.pages[1].extraction_method == "ocr"
    assert result.pages[2].extraction_method == "digital"

    all_items = [i for c in result.categories for i in c.items]
    by_exact_name = {i.name: i for i in all_items}

    # Duplicate variants of Paneer Tikka must be flagged and share a duplicate_group_id
    dup_group_ids = set()
    for dup_name in expected["duplicate_group_names"]:
        assert dup_name in by_exact_name
        assert "possible_duplicate" in by_exact_name[dup_name].validation_flags
        assert by_exact_name[dup_name].duplicate_group_id
        dup_group_ids.add(by_exact_name[dup_name].duplicate_group_id)
    assert len(dup_group_ids) == 1

    # Genuinely different dishes must NOT be flagged as duplicates
    for distinct_name in expected["non_duplicate_names"]:
        assert distinct_name in by_exact_name
        assert "possible_duplicate" not in by_exact_name[distinct_name].validation_flags


def test_menu_import_api_workflow_and_error_handling(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}

    # 1. Error handling: empty, unsupported, corrupted, password-protected
    assert client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("empty.pdf", b"", "application/pdf")},
        headers=admin_headers,
    ).status_code == 400

    assert client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("notes.txt", b"hello world", "text/plain")},
        headers=admin_headers,
    ).status_code == 400

    assert client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("bad.pdf", b"%PDF-1.4\ncorrupted-garbage", "application/pdf")},
        headers=admin_headers,
    ).status_code == 400

    # Password-protected PDF
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((50, 50), "Secret Menu 100")
    enc_bytes = doc.tobytes(
        encryption=fitz.PDF_ENCRYPT_AES_256,
        owner_pw="owner123",
        user_pw="user123",
    )
    doc.close()
    pw_res = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("locked.pdf", enc_bytes, "application/pdf")},
        headers=admin_headers,
    )
    assert pw_res.status_code == 400
    assert "password" in pw_res.json()["detail"].lower()

    # Non-admin forbidden
    pdf_bytes, _ = _load_fixture("05_variants_menu")
    assert client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("menu.pdf", pdf_bytes, "application/pdf")},
        headers=waiter_headers,
    ).status_code == 403

    # 2. Full upload -> status -> preview -> pdf -> edit -> approve workflow
    up_res = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("variants.pdf", pdf_bytes, "application/pdf")},
        data={"tax_rate_percent": "5"},
        headers=admin_headers,
    )
    assert up_res.status_code == 200, up_res.text
    job_id = up_res.json()["id"]

    status_res = client.get(f"/api/v1/menu-import/{job_id}", headers=admin_headers)
    assert status_res.status_code == 200
    assert status_res.json()["processing_status"] == "ready_for_review"

    pdf_res = client.get(f"/api/v1/menu-import/{job_id}/pdf?token={admin_token}")
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"].startswith("application/pdf")

    prev_res = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=admin_headers)
    assert prev_res.status_code == 200
    prev = prev_res.json()
    assert prev["summary"]["total_items"] == 3

    # Rename a category and edit an item price
    bev_cat = next(c for c in prev["categories"] if c["category_name"] == "Beverages")
    cat_upd = client.put(
        f"/api/v1/menu-import/{job_id}/categories",
        json={"categories": [{"id": bev_cat["id"], "category_name": "Cafe Beverages"}]},
        headers=admin_headers,
    )
    assert cat_upd.status_code == 200

    cold_coffee = next(i for i in bev_cat["items"] if i["item_name"] == "Cold Coffee")
    item_upd = client.put(
        f"/api/v1/menu-import/{job_id}/items/{cold_coffee['id']}",
        json={"description": "Chilled espresso with milk"},
        headers=admin_headers,
    )
    assert item_upd.status_code == 200
    assert item_upd.json()["description"] == "Chilled espresso with milk"

    # Approve all valid items into production tables
    app_res = client.post(
        f"/api/v1/menu-import/{job_id}/approve",
        json={"approve_all_valid": True},
        headers=admin_headers,
    )
    assert app_res.status_code == 200, app_res.text
    assert app_res.json()["items_created"] == 3

    # Verify live menu items & variants in DB
    live_items = {i["name"]: i for i in client.get("/api/v1/menu/items").json()}
    assert "Cold Coffee" in live_items
    assert len(live_items["Cold Coffee"]["variants"]) == 2
    assert live_items["Cold Coffee"]["description"] == "Chilled espresso with milk"


def _pdf_from_draw_fn(draw_fn) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    draw_fn(c)
    c.save()
    return buf.getvalue()


def test_keyword_dishes_not_classified_as_categories():
    def _draw(c):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 790, "Charcoal & Clay")
        c.setFont("Helvetica", 11)
        c.drawString(50, 765, "Paneer Tikka   $12.50")
        c.drawString(50, 745, "Aloo Chaat")
        c.drawString(50, 725, "Dal Makhani")
        c.drawString(50, 710, "Black lentils simmered overnight with cream and butter")
        c.drawString(50, 695, "240")
        c.drawString(50, 675, "Jeera Rice   160")

        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 635, "Kettle & Roast")
        c.setFont("Helvetica", 11)
        c.drawString(50, 610, "Masala Tea   AED 15")
        c.drawString(50, 590, "Filter Coffee   £4.50")
        c.drawString(50, 570, "Green Tea")
        c.drawString(50, 550, "Cold Coffee")
        c.drawString(65, 535, "Regular   100")
        c.drawString(65, 520, "Large   150")

    result = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw), filename="keyword_dishes.pdf")
    cat_names = [c.name for c in result.categories]
    assert cat_names == ["Charcoal & Clay", "Kettle & Roast"]

    by_cat = {c.name: {i.name: i for i in c.items} for c in result.categories}
    for dish_name in ("Paneer Tikka", "Aloo Chaat", "Dal Makhani", "Jeera Rice"):
        assert dish_name in by_cat["Charcoal & Clay"]
        assert dish_name not in cat_names
    for bev_name in ("Masala Tea", "Filter Coffee", "Green Tea", "Cold Coffee"):
        assert bev_name in by_cat["Kettle & Roast"]
        assert bev_name not in cat_names

    assert by_cat["Charcoal & Clay"]["Paneer Tikka"].price_rupees == 12.5
    assert by_cat["Charcoal & Clay"]["Aloo Chaat"].price_rupees is None
    assert "missing_price" in by_cat["Charcoal & Clay"]["Aloo Chaat"].validation_flags
    assert by_cat["Charcoal & Clay"]["Dal Makhani"].price_rupees == 240.0
    assert "simmered overnight" in (by_cat["Charcoal & Clay"]["Dal Makhani"].description or "")
    assert by_cat["Kettle & Roast"]["Masala Tea"].price_rupees == 15.0
    assert by_cat["Kettle & Roast"]["Filter Coffee"].price_rupees == 4.5
    assert by_cat["Kettle & Roast"]["Green Tea"].price_rupees is None
    assert "missing_price" in by_cat["Kettle & Roast"]["Green Tea"].validation_flags
    assert [(v.variant_name, v.price_rupees) for v in by_cat["Kettle & Roast"]["Cold Coffee"].variants] == [
        ("Regular", 100.0),
        ("Large", 150.0),
    ]


def test_unfamiliar_categories_multipage_continuation_and_multilingual():
    def _draw(c):
        # Page 1: unfamiliar sections + European comma price + start of a continued category
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 790, "From The Hearth")
        c.setFont("Helvetica", 11)
        c.drawString(50, 765, "Charred Leek Terrine   310")
        c.drawString(50, 745, "Smoked Burrata Flatbread   390")

        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 705, "Entrées Chaudes")
        c.setFont("Helvetica", 11)
        c.drawString(50, 680, "Soupe à l'Oignon   9,50 €")
        c.drawString(50, 660, "Gratin Dauphinois   €14,00")

        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 620, "Coastal Curations")
        c.setFont("Helvetica", 11)
        c.drawString(50, 595, "Malabar Prawn Curry   420")

        # Page 2: continues Coastal Curations without repeating header, including an unpriced item
        c.showPage()
        c.setFont("Helvetica", 11)
        c.drawString(50, 790, "Dal Makhani")
        c.drawString(50, 770, "Appam & Stew   260")

        # Page 3: explicit "(Contd.)" header merges into Coastal Curations, then new unfamiliar section
        c.showPage()
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 790, "Coastal Curations (Contd.)")
        c.setFont("Helvetica", 11)
        c.drawString(50, 765, "Coconut Rice   180")

        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 725, "Sweet Finales")
        c.setFont("Helvetica", 11)
        c.drawString(50, 700, "Cardamom Crème Brûlée   220")

    result = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw), filename="unfamiliar_multipage.pdf")
    by_cat = {c.name: {i.name: i for i in c.items} for c in result.categories}
    assert list(by_cat.keys()) == ["From The Hearth", "Entrées Chaudes", "Coastal Curations", "Sweet Finales"]
    assert by_cat["Entrées Chaudes"]["Soupe à l'Oignon"].price_rupees == 9.5
    assert by_cat["Entrées Chaudes"]["Gratin Dauphinois"].price_rupees == 14.0

    coastal_items = by_cat["Coastal Curations"]
    assert set(coastal_items.keys()) == {"Malabar Prawn Curry", "Dal Makhani", "Appam & Stew", "Coconut Rice"}
    assert coastal_items["Dal Makhani"].price_rupees is None
    assert "missing_price" in coastal_items["Dal Makhani"].validation_flags
    assert "Cardamom Crème Brûlée" in by_cat["Sweet Finales"]

    # Also verify non-Latin Unicode scripts (Devanagari / CJK) in context-aware parser
    from backend.app.services.menu_import.menu_parser import parse_ordered_pages
    from backend.app.services.menu_import.models import PageExtraction, TextLine

    unicode_page = PageExtraction(
        page_number=1,
        width=595.0,
        height=842.0,
        extraction_method="digital",
        lines=[
            TextLine("विशेष व्यंजन", 1, 50, 40, 180, 60, font_size=15.0, is_bold=True),
            TextLine("पनीर टिक्का   240", 1, 50, 70, 210, 85, font_size=11.0, is_bold=False),
            TextLine("दाल मखनी   220", 1, 50, 92, 200, 107, font_size=11.0, is_bold=False),
            TextLine("前菜", 1, 50, 130, 110, 150, font_size=15.0, is_bold=True),
            TextLine("枝豆   ¥480", 1, 50, 160, 170, 175, font_size=11.0, is_bold=False),
        ],
    )
    uni_cats = {c.name: {i.name: i.price_rupees for i in c.items} for c in parse_ordered_pages([unicode_page])}
    assert uni_cats == {
        "विशेष व्यंजन": {"पनीर टिक्का": 240.0, "दाल मखनी": 220.0},
        "前菜": {"枝豆": 480.0},
    }


def test_multicolumn_categories_centered_banner_and_variants():
    def _draw(c):
        # Two columns with multiple categories per column
        c.setFont("Helvetica-Bold", 14)
        c.drawString(40, 790, "Woodfired Bites")
        c.setFont("Helvetica", 11)
        c.drawString(40, 765, "Paneer Tikka   240")
        c.drawString(40, 745, "Aloo Chaat   120")

        c.setFont("Helvetica-Bold", 14)
        c.drawString(40, 705, "Slow Simmered")
        c.setFont("Helvetica", 11)
        c.drawString(40, 680, "Dal Makhani   260")

        c.setFont("Helvetica-Bold", 14)
        c.drawString(320, 790, "Kettle & Press")
        c.setFont("Helvetica", 11)
        c.drawString(320, 765, "Artisan Tea   Small $4.00 / Medium $5.50 / Large $7.00")
        c.drawString(320, 745, "Masala Chai")
        c.drawString(335, 730, "Cup   90")
        c.drawString(335, 715, "Pot   170")

        # Centered full-width banner below columns
        c.setFont("Helvetica-Bold", 14)
        c.drawCentredString(297, 650, "House Craft Brews")
        c.setFont("Helvetica-Bold", 10)
        c.drawString(180, 625, "Regular")
        c.drawString(240, 625, "Large")
        c.setFont("Helvetica", 11)
        c.drawString(40, 605, "Cold Coffee")
        c.drawString(180, 605, "110")
        c.drawString(240, 605, "160")
        c.drawString(320, 605, "Iced Latte   180")

    result = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw), filename="multicolumn_variants.pdf")
    by_cat = {c.name: {i.name: i for i in c.items} for c in result.categories}
    assert {"Woodfired Bites", "Slow Simmered", "Kettle & Press", "House Craft Brews"}.issubset(by_cat.keys())
    assert "Paneer Tikka" in by_cat["Woodfired Bites"]
    assert "Aloo Chaat" in by_cat["Woodfired Bites"]
    assert "Dal Makhani" in by_cat["Slow Simmered"]
    assert [(v.variant_name, v.price_rupees) for v in by_cat["Kettle & Press"]["Artisan Tea"].variants] == [
        ("Small", 4.0),
        ("Medium", 5.5),
        ("Large", 7.0),
    ]
    assert [(v.variant_name, v.price_rupees) for v in by_cat["Kettle & Press"]["Masala Chai"].variants] == [
        ("Cup", 90.0),
        ("Pot", 170.0),
    ]
    assert [(v.variant_name, v.price_rupees) for v in by_cat["House Craft Brews"]["Cold Coffee"].variants] == [
        ("Regular", 110.0),
        ("Large", 160.0),
    ]
    assert by_cat["House Craft Brews"]["Iced Latte"].price_rupees == 180.0


def test_scanned_pdf_unfamiliar_bold_and_keyword_dishes():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1200, 900), "white")
    draw = ImageDraw.Draw(img)
    try:
        fb = ImageFont.truetype("arialbd.ttf", 34)
        fr = ImageFont.truetype("arial.ttf", 24)
    except Exception:
        fb = ImageFont.load_default()
        fr = fb

    draw.text((50, 50), "From The Hearth", fill="black", font=fb)
    draw.text((50, 120), "Paneer Tikka   240", fill="black", font=fr)
    draw.text((50, 170), "Dal Makhani   260", fill="black", font=fr)
    draw.text((50, 220), "Aloo Chaat   120", fill="black", font=fr)
    draw.text((50, 300), "Tea & Coffee Lounge", fill="black", font=fb)
    draw.text((50, 370), "Masala Tea   45", fill="black", font=fr)
    draw.text((50, 420), "Filter Coffee   75", fill="black", font=fr)

    buf = io.BytesIO()
    img.save(buf, format="PDF")
    result = extract_menu_from_pdf_bytes(buf.getvalue(), filename="scanned_unfamiliar.pdf")
    assert result.pages[0].extraction_method == "ocr"
    by_cat = {c.name: {i.name: i for i in c.items} for c in result.categories}
    assert set(by_cat.keys()) == {"From The Hearth", "Tea & Coffee Lounge"}
    assert set(by_cat["From The Hearth"].keys()) == {"Paneer Tikka", "Dal Makhani", "Aloo Chaat"}
    assert set(by_cat["Tea & Coffee Lounge"].keys()) == {"Masala Tea", "Filter Coffee"}


def test_uncertain_headings_and_uppercase_dishes_flagged_for_review(client):
    # Part A: Uppercase dishes without visual heading hierarchy are NOT silently made categories
    flat_upper_pdf = _pdf_from_draw_fn(
        lambda c: (
            c.setFont("Helvetica", 11),
            c.drawString(50, 780, "PANEER TIKKA   220"),
            c.drawString(50, 760, "DAL MAKHANI"),
            c.drawString(50, 740, "ALOO CHAAT   120"),
        )
    )
    res_flat = extract_menu_from_pdf_bytes(flat_upper_pdf, filename="uppercase_dishes.pdf")
    assert len(res_flat.categories) == 1
    assert res_flat.categories[0].is_unclassified is True
    assert {i.name for i in res_flat.categories[0].items} == {"PANEER TIKKA", "DAL MAKHANI", "ALOO CHAAT"}
    for it in res_flat.categories[0].items:
        assert "unclassified_category" in it.validation_flags

    # Part B: Conflicting/uncertain mid-page heading routes uncertain items to Unclassified Items for Admin review
    uncertain_pdf = _pdf_from_draw_fn(
        lambda c: (
            c.setFont("Helvetica-Bold", 15),
            c.drawString(50, 790, "Woodfired Creations"),
            c.setFont("Helvetica", 11),
            c.drawString(50, 765, "Truffle Flatbread   340"),
            c.drawString(50, 745, "Smoked Corn Tart   260"),
            c.setFont("Helvetica-Bold", 11),
            c.drawString(50, 705, "Seasonal Board"),
            c.setFont("Helvetica", 11),
            c.drawString(50, 680, "Herb Roasted Squash   290"),
            c.drawString(50, 660, "Charred Broccoli   240"),
        )
    )
    res_unc = extract_menu_from_pdf_bytes(uncertain_pdf, filename="uncertain_heading.pdf")
    cat_names = [c.name for c in res_unc.categories]
    assert "Woodfired Creations" in cat_names
    assert "Seasonal Board" not in cat_names
    assert "Unclassified Items" in cat_names

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}
    up_res = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("uncertain.pdf", uncertain_pdf, "application/pdf")},
        headers=headers,
    )
    assert up_res.status_code == 200
    job_id = up_res.json()["id"]
    prev = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    assert prev["summary"]["unclassified_items"] >= 2
    unclass_cat = next(c for c in prev["categories"] if c["is_unclassified"])
    flagged_names = {i["item_name"]: i for i in unclass_cat["items"]}
    assert "Seasonal Board" in flagged_names
    assert flagged_names["Seasonal Board"]["review_status"] == "needs_review"
    assert "uncertain_category" in flagged_names["Seasonal Board"]["validation_flags"]
    assert flagged_names["Herb Roasted Squash"]["review_status"] == "needs_review"
    assert flagged_names["Herb Roasted Squash"]["is_selected"] is False


def test_table_serial_columns_side_by_side_pairs_and_boxed_layouts():
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

    # 1. Serial number table + 4-column side-by-side table
    buf1 = io.BytesIO()
    doc1 = SimpleDocTemplate(buf1, pagesize=A4)
    tbl1 = Table(
        [
            ["Sr.", "Dish", "Half", "Full"],
            ["ARTISANAL GRILLS", "", "", ""],
            ["1", "Paneer Tikka", "160", "280"],
            ["2", "Chicken Tikka", "190", "320"],
        ],
        colWidths=[50, 180, 80, 80],
    )
    tbl1.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))

    tbl2 = Table(
        [
            ["Dish", "Price", "Dish", "Price"],
            ["BEVERAGE LOUNGE", "", "", ""],
            ["Masala Tea", "45", "Filter Coffee", "75"],
            ["Mango Lassi", "120", "Virgin Mojito", "140"],
        ],
        colWidths=[130, 60, 130, 60],
    )
    tbl2.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))
    doc1.build([tbl1, tbl2])

    res1 = extract_menu_from_pdf_bytes(buf1.getvalue(), filename="complex_tables.pdf")
    by_cat1 = {c.name: {i.name: i for i in c.items} for c in res1.categories}
    assert set(by_cat1["Artisanal Grills"].keys()) == {"Paneer Tikka", "Chicken Tikka"}
    assert [(v.variant_name, v.price_rupees) for v in by_cat1["Artisanal Grills"]["Paneer Tikka"].variants] == [
        ("Half", 160.0),
        ("Full", 280.0),
    ]
    assert set(by_cat1["Beverage Lounge"].keys()) == {"Masala Tea", "Filter Coffee", "Mango Lassi", "Virgin Mojito"}
    assert by_cat1["Beverage Lounge"]["Filter Coffee"].price_rupees == 75.0

    # 2. Decorative 2-column boxed menu container (must NOT collapse multi-line dishes into one cell)
    def _draw_boxed(c):
        c.rect(30, 600, 250, 200)
        c.rect(300, 600, 250, 200)
        c.setFont("Helvetica-Bold", 14)
        c.drawString(45, 775, "Clay Oven Plates")
        c.drawString(315, 775, "Kettle Brews")
        c.setFont("Helvetica", 11)
        c.drawString(45, 745, "Paneer Tikka   240")
        c.drawString(45, 725, "Dal Makhani   260")
        c.drawString(45, 705, "Aloo Chaat   120")
        c.drawString(315, 745, "Masala Tea   50")
        c.drawString(315, 725, "Filter Coffee   75")
        c.drawString(315, 705, "Cold Coffee   140")

    res_boxed = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw_boxed), filename="boxed_menu.pdf")
    by_cat_box = {c.name: {i.name: i for i in c.items} for c in res_boxed.categories}
    assert set(by_cat_box["Clay Oven Plates"].keys()) == {"Paneer Tikka", "Dal Makhani", "Aloo Chaat"}
    assert set(by_cat_box["Kettle Brews"].keys()) == {"Masala Tea", "Filter Coffee", "Cold Coffee"}


def test_distinct_similar_items_not_marked_duplicate_and_catalog_match_flagged(client):
    # Similar names in different categories or with different prices/variants are NOT duplicates
    pdf_bytes = _pdf_from_draw_fn(
        lambda c: (
            c.setFont("Helvetica-Bold", 14),
            c.drawString(50, 790, "Hot Broths"),
            c.setFont("Helvetica", 11),
            c.drawString(50, 765, "Tomato Soup   130"),
            c.drawString(50, 745, "Cold Coffee   Regular 100"),
            c.setFont("Helvetica-Bold", 14),
            c.drawString(50, 700, "Cold Gazpachos"),
            c.setFont("Helvetica", 11),
            c.drawString(50, 675, "Tomato Soup   150"),
            c.drawString(50, 655, "Cold Coffee   Large 160"),
        )
    )
    res = extract_menu_from_pdf_bytes(pdf_bytes, filename="distinct_similar.pdf")
    for cat in res.categories:
        for item in cat.items:
            assert "possible_duplicate" not in item.validation_flags

    # Existing DB catalog duplicate matching during staged upload -> preview
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}
    # Ensure Cold Coffee (from earlier test in Beverage/Cafe Beverages) or Paneer Tikka Angara exists,
    # or create a known category+item and verify catalog match detection on upload.
    cat_res = client.post(
        "/api/v1/menu/categories",
        json={"name": "Catalog Match Test Cat", "display_order": 90},
        headers=headers,
    )
    if cat_res.status_code == 200:
        cat_id = cat_res.json()["id"]
    else:
        cat_id = next(c["id"] for c in client.get("/api/v1/menu/categories").json() if c["name"] == "Catalog Match Test Cat")
    stations = client.get("/api/v1/kitchen/stations").json()
    station_id = stations[0]["id"]
    client.post(
        "/api/v1/menu/items",
        json={
            "category_id": cat_id,
            "kitchen_station_id": station_id,
            "name": "Truffle Mushroom Soup",
            "code": "CATDUP-01",
            "base_price_paise": 28000,
            "tax_rate_percent": 5.0,
            "is_veg": True,
            "is_available": True,
        },
        headers=headers,
    )

    dup_pdf = _pdf_from_draw_fn(
        lambda c: (
            c.setFont("Helvetica-Bold", 14),
            c.drawString(50, 790, "Catalog Match Test Cat"),
            c.setFont("Helvetica", 11),
            c.drawString(50, 765, "Truffle Mushroom Soup   280"),
            c.drawString(50, 745, "Truffle Mushroom Soup   360"),
            c.drawString(50, 725, "Roasted Pumpkin Soup   210"),
        )
    )
    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("dup_catalog.pdf", dup_pdf, "application/pdf")},
        headers=headers,
    )
    assert up.status_code == 200
    prev = client.get(f"/api/v1/menu-import/{up.json()['id']}/preview", headers=headers).json()
    matched_cat = next(c for c in prev["categories"] if c["category_name"] == "Catalog Match Test Cat")
    assert matched_cat["duplicate_of_id"] == cat_id
    by_price = {int(i["price"]): i for i in matched_cat["items"]}
    assert "existing_catalog_match" in by_price[280]["validation_flags"]
    assert by_price[280]["duplicate_of_item_id"] is not None
    assert by_price[280]["is_selected"] is False
    # Same name with a different price is NOT flagged as an exact catalog duplicate
    assert "existing_catalog_match" not in by_price[360]["validation_flags"]
    assert by_price[360]["is_selected"] is True
    assert by_price[210]["is_selected"] is True

    # Clean up test item & category
    client.delete(f"/api/v1/menu/categories/{cat_id}?force=true", headers=headers)


def test_asymmetric_multicolumn_scanned_pdf_not_falsely_deskewed():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1200, 900), "white")
    draw = ImageDraw.Draw(img)
    try:
        fb = ImageFont.truetype("arialbd.ttf", 34)
        fr = ImageFont.truetype("arial.ttf", 24)
    except Exception:
        fb = ImageFont.load_default()
        fr = fb

    # Sparse diagonal placement across columns must NOT trigger false rotation
    draw.text((40, 40), "Woodfired Bites", fill="black", font=fb)
    draw.text((40, 100), "Paneer Tikka   240", fill="black", font=fr)
    draw.text((40, 150), "Aloo Chaat   120", fill="black", font=fr)
    draw.text((680, 500), "Kettle & Press", fill="black", font=fb)
    draw.text((680, 560), "Masala Tea   50", fill="black", font=fr)
    draw.text((680, 610), "Cold Coffee   140", fill="black", font=fr)

    buf = io.BytesIO()
    img.save(buf, format="PDF")
    res = extract_menu_from_pdf_bytes(buf.getvalue(), filename="asymmetric_scanned.pdf")
    by_cat = {c.name: {i.name: i.price_rupees for i in c.items} for c in res.categories}
    assert by_cat == {
        "Woodfired Bites": {"Paneer Tikka": 240.0, "Aloo Chaat": 120.0},
        "Kettle & Press": {"Masala Tea": 50.0, "Cold Coffee": 140.0},
    }


def test_multipage_digital_performance_progress_and_table_gating():
    import time
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    expected_total = 0
    for pg in range(10):
        y = h - 50
        c.setFont("Helvetica-Bold", 15)
        c.drawString(40, y, f"Course {pg + 1} Left")
        c.drawString(w / 2 + 15, y, f"Course {pg + 1} Right")
        y -= 28
        for row in range(15):
            c.setFont("Helvetica-Bold", 10.5)
            c.drawString(40, y, f"Dish Alpha {pg + 1}-{row + 1}   {150 + row * 10}")
            c.drawString(w / 2 + 15, y, f"Dish Beta {pg + 1}-{row + 1}   {250 + row * 10}")
            expected_total += 2
            y -= 26
        c.showPage()
    c.save()

    progress_events = []
    t0 = time.perf_counter()
    res = extract_menu_from_pdf_bytes(
        buf.getvalue(),
        filename="10p_fast.pdf",
        on_progress=lambda ev: progress_events.append(dict(ev)),
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    extracted_total = sum(len(cat.items) for cat in res.categories)
    assert res.total_pages == 10
    assert res.processed_pages == 10
    assert extracted_total == expected_total  # 300 dishes preserved with zero drops
    assert res.timings_ms["ocr_ms"] == 0.0
    assert elapsed_ms < 2500.0, f"10-page digital extraction took {elapsed_ms:.1f}ms (expected < 2500ms)"

    stages = [e["current_stage"] for e in progress_events]
    assert "Extracting digital text & tables" in stages
    assert "Analyzing layout & parsing menu items" in stages
    assert "Detecting duplicates" in stages
    assert any(e["items_extracted_so_far"] > 0 for e in progress_events)

    # Bordered table PDF still triggers pdfplumber extraction accurately after smart gating
    tbl_bytes, tbl_exp = _load_fixture("06_table_based_menu")
    tbl_res = extract_menu_from_pdf_bytes(tbl_bytes, filename="06_table_based_menu.pdf")
    tbl_items = [it for cat in tbl_res.categories for it in cat.items]
    assert len(tbl_items) == sum(len(c["items"]) for c in tbl_exp["categories"])


def test_concurrent_scanned_pages_and_low_quality_adaptive_retry(monkeypatch):
    from PIL import Image, ImageDraw, ImageFont
    from backend.app.services.menu_import import ocr_extractor
    from backend.app.services.menu_import.models import TextLine

    # 1. Real 3-page scanned PDF processed through bounded parallel OCR workers
    doc = fitz.open()
    expected_dishes = {}
    for idx, (cat_title, dish_a, p_a, dish_b, p_b) in enumerate(
        [
            ("MORNING BAKERY", "Almond Croissant", 180.0, "Iced Matcha Latte", 210.0),
            ("WOODFIRED PIES", "Truffle Mushroom Pizza", 540.0, "Burrata Margherita", 490.0),
            ("DESSERT STUDIO", "Burnt Basque Cheesecake", 320.0, "Espresso Tiramisu", 290.0),
        ],
        start=1,
    ):
        expected_dishes[cat_title.title()] = {dish_a: p_a, dish_b: p_b}
        img = Image.new("RGB", (900, 600), "white")
        draw = ImageDraw.Draw(img)
        try:
            f_head = ImageFont.truetype("arialbd.ttf", 34)
            f_item = ImageFont.truetype("arial.ttf", 24)
        except Exception:
            f_head = f_item = ImageFont.load_default()
        draw.text((50, 50), cat_title, fill="black", font=f_head)
        draw.text((50, 140), f"{dish_a}   {int(p_a)}", fill="black", font=f_item)
        draw.text((50, 210), f"{dish_b}   {int(p_b)}", fill="black", font=f_item)
        ibuf = io.BytesIO()
        img.save(ibuf, format="PDF")
        dpage = fitz.open(stream=ibuf.getvalue(), filetype="pdf")
        doc.insert_pdf(dpage)
        dpage.close()

    scanned_3p = doc.tobytes()
    doc.close()

    res = extract_menu_from_pdf_bytes(scanned_3p, filename="scanned_3p.pdf")
    assert res.total_pages == 3
    assert [p.extraction_method for p in res.pages] == ["ocr", "ocr", "ocr"]
    got_by_cat = {c.name: {i.name: i.price_rupees for i in c.items} for c in res.categories}
    for cat_nm, dishes in expected_dishes.items():
        assert got_by_cat[cat_nm] == dishes

    # 2. Low-quality OCR triggers higher-DPI/high-quality adaptive retry and keeps better output
    calls = []

    def _fake_ocr(fitz_page, page_number, ocr_languages, dpi, high_quality):
        calls.append((page_number, dpi, high_quality))
        if not high_quality:
            return [
                TextLine(text="Unreadable", page_number=page_number, x0=40, y0=40, x1=150, y1=60, source="ocr", ocr_confidence=0.41)
            ], 0.41, 0.03
        return [
            TextLine(text="Night Market", page_number=page_number, x0=40, y0=40, x1=200, y1=65, font_size=18, is_bold=True, source="ocr", ocr_confidence=0.61),
            TextLine(text="Dim Sum Basket   260", page_number=page_number, x0=40, y0=90, x1=280, y1=110, font_size=12, source="ocr", ocr_confidence=0.61),
        ], 0.61, 0.03

    monkeypatch.setattr(ocr_extractor, "_run_ocr_render_and_recognize", _fake_ocr)
    single_scan = Image.new("RGB", (600, 400), "white")
    sbuf = io.BytesIO()
    single_scan.save(sbuf, format="PDF")
    retry_res = extract_menu_from_pdf_bytes(sbuf.getvalue(), filename="retry_low_conf.pdf")
    assert len(calls) == 2
    assert calls[0][2] is False and calls[1][2] is True
    assert calls[1][1] > calls[0][1]
    assert retry_res.categories[0].name == "Night Market"
    item = retry_res.categories[0].items[0]
    assert item.name == "Dim Sum Basket"
    assert "low_ocr_confidence" in item.validation_flags


def test_right_aligned_multi_price_blocks_jittered_rows_and_wrapped_titles():
    def _draw_menu(c):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 800, "First Plates")
        c.setFont("Helvetica", 11)
        # Jittered y (+0.8pt / -0.8pt) between dish column and right-aligned slash multi-prices
        c.drawString(50, 770.0, "Smoked Cottage Skewers o.")
        c.drawString(470, 770.8, "210 / 260")
        c.drawString(50, 754.0, "Chargrilled paneer with smoked spices")
        c.drawString(50, 730.0, "Seasonal Bowl - Mint/")
        c.drawString(470, 729.3, "175 / 195")
        c.drawString(50, 714.0, "Tamarind")
        c.drawString(50, 690.0, "Warm Spinach Galette o.")
        c.drawString(470, 690.5, "180/195/205")
        c.drawString(50, 674.0, "Spinach simmered with smoked tofu")
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 635, "Island Toasties")
        c.setFont("Helvetica", 11)
        c.drawString(50, 610, "Herbed Cheese Panini")
        c.drawString(470, 610.6, "220")
        c.setFont("Helvetica", 8)
        c.drawString(50, 40, "We levy 5% service charge across all tables.")

    res = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw_menu), filename="multi_price_right.pdf")
    by_cat = {c.name: {i.name: i for i in c.items} for c in res.categories}

    assert set(by_cat.keys()) == {"First Plates", "Island Toasties"}
    fp = by_cat["First Plates"]
    assert "Smoked Cottage Skewers" in fp
    assert fp["Smoked Cottage Skewers"].price_rupees == 210.0
    assert fp["Smoked Cottage Skewers"].description == "Chargrilled paneer with smoked spices"
    assert [(v.variant_name, v.price_rupees) for v in fp["Smoked Cottage Skewers"].variants] == [
        ("Half", 210.0),
        ("Full", 260.0),
    ]

    assert "Seasonal Bowl - Mint/Tamarind" in fp
    assert [(v.variant_name, v.price_rupees) for v in fp["Seasonal Bowl - Mint/Tamarind"].variants] == [
        ("Half", 175.0),
        ("Full", 195.0),
    ]

    assert "Warm Spinach Galette" in fp
    assert fp["Warm Spinach Galette"].description == "Spinach simmered with smoked tofu"
    assert len(fp["Warm Spinach Galette"].variants) == 3

    it = by_cat["Island Toasties"]
    assert it["Herbed Cheese Panini"].price_rupees == 220.0
    assert all("service charge" not in i.name.lower() for c in res.categories for i in c.items)


def test_mixed_zone_single_plus_two_column_and_station_word_boundaries():
    from backend.app.services.menu_pdf_parser import infer_station_code

    def _draw_mixed(c):
        # Top single-column zone spanning across middle gutter
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 800, "Artisan Refreshers")
        c.setFont("Helvetica", 11)
        c.drawString(50, 775, "Fresh Mint Coolers with Rock Salt & Citrus")
        c.drawString(500, 775, "135")
        c.drawString(50, 755, "Spiced Kokum Sparkler with Ginger Infusion")
        c.drawString(500, 755, "150")

        # Bottom two-column zone with separate categories on left & right
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 680, "Warm Broths")
        c.drawString(320, 680, "Garden Bowls")
        c.setFont("Helvetica", 11)
        c.drawString(50, 655, "Sweet Corn Broth")
        c.drawString(245, 655, "165")
        c.drawString(50, 635, "Lemon Coriander Soup")
        c.drawString(245, 635, "155")

        c.drawString(320, 655, "Kachumber Toss")
        c.drawString(515, 655, "130")
        c.drawString(320, 635, "Boondi Curd Bowl")
        c.drawString(515, 635, "145")

    res = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw_mixed), filename="mixed_zones.pdf")
    by_cat = {c.name: {i.name: i.price_rupees for i in c.items} for c in res.categories}
    assert set(by_cat.keys()) == {"Artisan Refreshers", "Warm Broths", "Garden Bowls"}
    assert len(by_cat["Artisan Refreshers"]) == 2
    assert by_cat["Warm Broths"] == {"Sweet Corn Broth": 165.0, "Lemon Coriander Soup": 155.0}
    assert by_cat["Garden Bowls"] == {"Kachumber Toss": 130.0, "Boondi Curd Bowl": 145.0}

    # Word-boundary kitchen station resolution (no 'lassi' in 'unclassified', no 'sweet' in 'sweet corn')
    assert infer_station_code("Unclassified Items", "Aloo Chaat") == "MAIN"
    assert infer_station_code("Soup", "Sweet Corn Soup") == "MAIN"
    assert infer_station_code("Meals", "Shrikhand Puri") == "MAIN"
    assert infer_station_code("Hot Beverages", "Filter Coffee") == "BEV"
    assert infer_station_code("Sandwiches", "Club Sandwich") == "BAKE"
    assert infer_station_code("Desserts", "Kesar Kulfi") == "DESSERT"


def test_inline_extra_surcharge_note_attached_not_counted_as_separate_dish():
    def _draw_surcharge(c):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(50, 800, "Cold Shakes")
        c.setFont("Helvetica", 11)
        c.drawString(50, 770, "Berry Milk Shake")
        c.drawString(480, 770, "220")
        c.drawString(50, 750, "Mango Milk Shake (In Season)")
        c.drawString(480, 750, "250")
        c.drawString(50, 730, "Milk Shake with Ice Cream Rs. 50 Extra")
        c.drawString(50, 710, "Peach Cooler")
        c.drawString(480, 710, "195")

    res = extract_menu_from_pdf_bytes(_pdf_from_draw_fn(_draw_surcharge), filename="surcharge_note.pdf")
    by_cat = {c.name: {i.name: i for i in c.items} for c in res.categories}
    assert set(by_cat.keys()) == {"Cold Shakes"}
    shakes = by_cat["Cold Shakes"]
    assert set(shakes.keys()) == {"Berry Milk Shake", "Mango Milk Shake (In Season)", "Peach Cooler"}
    assert "Milk Shake with Ice Cream Rs. 50 Extra" in (shakes["Mango Milk Shake (In Season)"].description or "")
