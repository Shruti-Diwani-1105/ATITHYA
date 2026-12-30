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
