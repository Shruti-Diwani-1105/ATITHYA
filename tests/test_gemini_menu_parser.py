import io
import json
import httpx
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from backend.app.services.menu_import import gemini_parser
from backend.app.services.menu_import.pipeline import extract_menu_from_pdf_bytes
from tests.conftest import get_auth_token


def _make_simple_pdf(lines_per_page):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for page_lines in lines_per_page:
        y = 780
        for txt, bold, size in page_lines:
            c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
            c.drawString(50, y, txt)
            y -= size + 10
        c.showPage()
    c.save()
    return buf.getvalue()


def test_gemini_parser_validates_hierarchy_currencies_cleanups_and_continuation(monkeypatch):
    pdf_bytes = _make_simple_pdf([
        [("Espresso Bar", True, 16), ("Cortado 4.50", False, 11)],
        [("Matcha Latte 6.00", False, 11)],
    ])

    def _fake_http_post(url, headers=None, json=None, timeout=None):
        user_text = json["contents"][0]["parts"][0]["text"]
        if "page 1 of 2" in user_text:
            body = {
                "page_number": 1,
                "contains_menu_content": True,
                "detected_currency": "USD",
                "excluded_non_menu_types": ["logo", "address"],
                "sections": [
                    {
                        "section_type": "category",
                        "category_name": "Roastery & Tea",
                        "confidence": 0.95,
                        "items": [],
                        "subcategories": [
                            {
                                "name": "Espresso Bar",
                                "confidence": 0.92,
                                "items": [
                                    {
                                        "name": "Cortado 4.50",
                                        "description": "Double ristretto with silky milk",
                                        "price": 4.5,
                                        "currency": "USD",
                                        "variants": [],
                                        "dietary": "veg",
                                        "source_page": 1,
                                        "confidence": 0.95,
                                        "uncertain_fields": [],
                                    },
                                    {
                                        "name": "Single Origin Pour Over",
                                        "description": None,
                                        "price": None,
                                        "currency": "USD",
                                        "variants": [
                                            {"variant_name": "Hot", "price": 5.0},
                                            {"variant_name": "Iced", "price": 5.5},
                                        ],
                                        "dietary": "veg",
                                        "source_page": 1,
                                        "confidence": 0.93,
                                        "uncertain_fields": [],
                                    },
                                ],
                            }
                        ],
                    },
                    {
                        "section_type": "category",
                        "category_name": "Seasonal Plates",
                        "confidence": 0.9,
                        "items": [
                            {
                                "name": "https://fliphtml5.com/demo/123",
                                "price": 1.0,
                                "dietary": "unknown",
                                "source_page": 1,
                            },
                            {
                                "name": "Truffle Brioche",
                                "description": "All government taxes as applicable",
                                "price": None,
                                "dietary": "veg",
                                "source_page": 1,
                                "confidence": 0.85,
                            },
                        ],
                        "subcategories": [],
                    },
                ],
            }
        else:
            body = {
                "page_number": 2,
                "contains_menu_content": True,
                "detected_currency": "USD",
                "excluded_non_menu_types": ["footer"],
                "sections": [
                    {
                        "section_type": "continues_previous",
                        "category_name": None,
                        "confidence": 0.88,
                        "items": [
                            {
                                "name": "Smoked Duck Benedict",
                                "description": "Poached egg & citrus hollandaise",
                                "price": 16.5,
                                "currency": "USD",
                                "variants": [],
                                "dietary": "non_veg",
                                "source_page": 2,
                                "confidence": 0.94,
                                "uncertain_fields": [],
                            }
                        ],
                        "subcategories": [],
                    },
                    {
                        "section_type": "unassigned",
                        "category_name": None,
                        "confidence": 0.4,
                        "items": [
                            {
                                "name": "Mystery Chef Tasting Bite",
                                "price": -10,
                                "dietary": "unknown",
                                "source_page": 2,
                                "confidence": 0.8,
                            }
                        ],
                        "subcategories": [],
                    },
                ],
            }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]},
        )

    monkeypatch.setattr(gemini_parser, "resolve_gemini_api_key", lambda: "test-gemini-key")
    monkeypatch.setattr(gemini_parser.httpx, "post", _fake_http_post)

    res = extract_menu_from_pdf_bytes(pdf_bytes, filename="cafe.pdf", use_gemini=True, require_gemini=True)
    assert res.parser_engine == "gemini"
    assert res.structured_menu["detected_currencies"] == ["USD"]
    assert [c["name"] for c in res.structured_menu["categories"]] == ["Roastery & Tea", "Seasonal Plates"]
    assert [s["name"] for s in res.structured_menu["categories"][0]["subcategories"]] == ["Espresso Bar"]

    by_cat = {c.name: {i.name: i for i in c.items} for c in res.categories}
    assert "Roastery & Tea - Espresso Bar" in by_cat
    assert "Cortado" in by_cat["Roastery & Tea - Espresso Bar"]  # trailing 4.50 stripped from name
    cortado = by_cat["Roastery & Tea - Espresso Bar"]["Cortado"]
    assert cortado.price_rupees == 4.5
    assert cortado.currency == "USD"
    assert cortado.is_veg is True

    pour = by_cat["Roastery & Tea - Espresso Bar"]["Single Origin Pour Over"]
    assert [(v.variant_name, v.price_rupees) for v in pour.variants] == [("Hot", 5.0), ("Iced", 5.5)]

    # Non-menu URL item excluded, non-menu disclaimer description stripped, continuation attached
    assert "https://fliphtml5.com/demo/123" not in by_cat["Seasonal Plates"]
    brioche = by_cat["Seasonal Plates"]["Truffle Brioche"]
    assert brioche.description is None
    assert "missing_price" in brioche.validation_flags
    assert "Smoked Duck Benedict" in by_cat["Seasonal Plates"]
    assert by_cat["Seasonal Plates"]["Smoked Duck Benedict"].is_veg is False

    # Unassigned dish with negative price is preserved cleanly under Unclassified Items with missing_price
    assert "Unclassified Items" in by_cat
    bite = by_cat["Unclassified Items"]["Mystery Chef Tasting Bite"]
    assert bite.price_paise is None
    assert "missing_price" in bite.validation_flags
    assert "unclassified_category" in bite.validation_flags


def test_gemini_malformed_json_retries_once_and_non_menu_page_is_skipped(monkeypatch):
    pdf_bytes = _make_simple_pdf([
        [("Welcome to Harbor Bistro", True, 16), ("Open daily 9am - 11pm", False, 11)],
        [("Raw Bar", True, 16), ("Oyster Trio 420", False, 11)],
    ])
    calls = {"p2": 0}

    def _fake_post(url, headers=None, json=None, timeout=None):
        user_text = json["contents"][0]["parts"][0]["text"]
        if "page 1 of 2" in user_text:
            body = {
                "page_number": 1,
                "contains_menu_content": False,
                "excluded_non_menu_types": ["welcome", "opening_hours"],
                "sections": [],
            }
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

        calls["p2"] += 1
        if calls["p2"] == 1:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{not valid json"}]}}]})

        body = {
            "page_number": 2,
            "contains_menu_content": True,
            "detected_currency": "INR",
            "sections": [
                {
                    "section_type": "category",
                    "category_name": "Raw Bar",
                    "confidence": 0.96,
                    "items": [
                        {
                            "name": "Oyster Trio",
                            "price": 420,
                            "currency": "INR",
                            "dietary": "non_veg",
                            "source_page": 2,
                            "confidence": 0.96,
                        }
                    ],
                    "subcategories": [],
                }
            ],
        }
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

    monkeypatch.setattr(gemini_parser, "resolve_gemini_api_key", lambda: "test-gemini-key")
    monkeypatch.setattr(gemini_parser.httpx, "post", _fake_post)

    res = extract_menu_from_pdf_bytes(pdf_bytes, filename="raw_bar.pdf", use_gemini=True, require_gemini=True)
    assert calls["p2"] == 2
    assert [c.name for c in res.categories] == ["Raw Bar"]
    assert [i.name for i in res.categories[0].items] == ["Oyster Trio"]


def test_gemini_end_to_end_import_creates_dynamic_categories_without_predefined_defaults(client, monkeypatch):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}
    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200
    for c in client.get("/api/v1/menu/categories").json():
        client.delete(f"/api/v1/menu/categories/{c['id']}?force=true", headers=headers)

    pdf_bytes = _make_simple_pdf([[("Robata Grill", True, 16), ("Wagyu Skewer 850", False, 11)]])

    def _fake_post(url, headers=None, json=None, timeout=None):
        body = {
            "page_number": 1,
            "contains_menu_content": True,
            "detected_currency": "INR",
            "sections": [
                {
                    "section_type": "category",
                    "category_name": "Robata Grill",
                    "confidence": 0.95,
                    "items": [
                        {
                            "name": "Wagyu Skewer",
                            "description": "Bincho charcoal glaze",
                            "price": 850,
                            "currency": "INR",
                            "dietary": "non_veg",
                            "source_page": 1,
                            "confidence": 0.95,
                        }
                    ],
                    "subcategories": [],
                }
            ],
        }
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

    monkeypatch.setattr(gemini_parser, "resolve_gemini_api_key", lambda: "test-gemini-key")
    monkeypatch.setattr(gemini_parser.httpx, "post", _fake_post)

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("izakaya.pdf", pdf_bytes, "application/pdf")},
        data={"tax_rate_percent": "5", "auto_import": "true"},
        headers=headers,
    )
    assert up.status_code == 200, up.text
    job = client.get(f"/api/v1/menu-import/{up.json()['id']}", headers=headers).json()
    assert job["saved_items_count"] == 1
    assert job["unresolved_items_count"] == 0

    cats = {c["name"]: c for c in client.get("/api/v1/menu/categories?non_empty_only=true").json()}
    assert set(cats.keys()) == {"Robata Grill"}
    items = client.get("/api/v1/menu/items", headers=headers).json()
    assert any(it["name"] == "Wagyu Skewer" and it["category_name"] == "Robata Grill" and it["base_price_paise"] == 85000 for it in items)

    # Restore clean catalog seed state for subsequent test modules
    from backend.app.database.init_db import init_db
    from backend.app.database.session import SessionLocal

    assert client.delete("/api/v1/menu/items", headers=headers).status_code == 200
    for c in client.get("/api/v1/menu/categories").json():
        client.delete(f"/api/v1/menu/categories/{c['id']}?force=true", headers=headers)
    db = SessionLocal()
    try:
        init_db(db)
    finally:
        db.close()


def test_gemini_transient_rate_limit_recovery_preserves_all_pages(monkeypatch):
    pdf_bytes = _make_simple_pdf([
        [("Mezze", True, 16), ("Hummus 240", False, 11)],
        [("Grill", True, 16), ("Adana Kebab 520", False, 11)],
        [("Kunafa 290", False, 11)],
    ])
    attempts = {"p1": 0, "p2": 0, "p3": 0}
    sleeps = []

    def _fake_post(url, headers=None, json=None, timeout=None):
        user_text = json["contents"][0]["parts"][0]["text"]
        if "page 1 of 3" in user_text:
            attempts["p1"] += 1
            body = {
                "page_number": 1,
                "contains_menu_content": True,
                "detected_currency": "INR",
                "sections": [
                    {
                        "section_type": "category",
                        "category_name": "Mezze",
                        "items": [{"name": "Hummus", "price": 240, "source_page": 1}],
                        "subcategories": [],
                    }
                ],
            }
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

        if "page 2 of 3" in user_text:
            attempts["p2"] += 1
            if attempts["p2"] <= 6:
                return httpx.Response(
                    429,
                    json={"error": {"code": 429, "message": "Rate limit", "details": [{"retryDelay": "12s"}]}},
                )
            body = {
                "page_number": 2,
                "contains_menu_content": True,
                "detected_currency": "INR",
                "sections": [
                    {
                        "section_type": "category",
                        "category_name": "Grill",
                        "items": [{"name": "Adana Kebab", "price": 520, "source_page": 2}],
                        "subcategories": [],
                    }
                ],
            }
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

        attempts["p3"] += 1
        if attempts["p3"] <= 4:
            return httpx.Response(503, json={"error": {"code": 503, "message": "High demand"}})
        body = {
            "page_number": 3,
            "contains_menu_content": True,
            "detected_currency": "INR",
            "sections": [
                {
                    "section_type": "continues_previous",
                    "category_name": None,
                    "items": [{"name": "Kunafa", "price": 290, "source_page": 3}],
                    "subcategories": [],
                }
            ],
        }
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

    monkeypatch.setattr(gemini_parser, "resolve_gemini_api_key", lambda: "test-gemini-key")
    monkeypatch.setattr(gemini_parser.httpx, "post", _fake_post)
    monkeypatch.setattr(gemini_parser.time, "sleep", lambda s: sleeps.append(s))

    res = extract_menu_from_pdf_bytes(pdf_bytes, filename="levante.pdf", use_gemini=True, require_gemini=True)
    assert res.errors == []
    assert [c.name for c in res.categories] == ["Mezze", "Grill"]
    assert [i.name for i in res.categories[1].items] == ["Adana Kebab", "Kunafa"]
    assert any(s >= 10.0 for s in sleeps)


def test_gemini_fallback_metadata_and_full_ai_retry_replaces_old_items(client, monkeypatch):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}
    pdf_bytes = _make_simple_pdf([[("Charcoal Grill", True, 16), ("Lamb Chops 640", False, 11)]])

    state = {"online": False}

    def _fake_post(url, headers=None, json=None, timeout=None):
        if not state["online"]:
            raise httpx.ConnectError("offline during initial upload")
        body = {
            "page_number": 1,
            "contains_menu_content": True,
            "detected_currency": "INR",
            "sections": [
                {
                    "section_type": "category",
                    "category_name": "Charcoal Grill",
                    "confidence": 0.96,
                    "items": [{"name": "Lamb Chops", "price": 640, "dietary": "non_veg", "source_page": 1}],
                    "subcategories": [],
                }
            ],
        }
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}]})

    monkeypatch.setattr(gemini_parser, "resolve_gemini_api_key", lambda: "test-gemini-key")
    monkeypatch.setattr(gemini_parser.httpx, "post", _fake_post)
    gemini_parser._OFFLINE_COOLDOWN_UNTIL.clear()

    health = client.get("/health")
    assert health.status_code == 200
    assert "gemini_enabled" in health.json()

    up = client.post(
        "/api/v1/menu-import/upload",
        files={"file": ("charcoal.pdf", pdf_bytes, "application/pdf")},
        data={"tax_rate_percent": "5", "auto_import": "false"},
        headers=headers,
    )
    assert up.status_code == 200, up.text
    job_id = up.json()["id"]

    job_offline = client.get(f"/api/v1/menu-import/{job_id}", headers=headers).json()
    assert job_offline["parser_engine"] == "local_ocr_fallback"
    assert "offline" in (job_offline.get("fallback_reason") or "").lower()

    prev_offline = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    assert prev_offline["summary"]["parser_engine"] == "local_ocr_fallback"

    # Bring Gemini online, clear cooldown, and run full retry (failed_only=false)
    state["online"] = True
    gemini_parser._OFFLINE_COOLDOWN_UNTIL.clear()
    retry = client.post(
        f"/api/v1/menu-import/{job_id}/retry?failed_only=false&auto_import=false",
        headers=headers,
    )
    assert retry.status_code == 200, retry.text

    job_ai = client.get(f"/api/v1/menu-import/{job_id}", headers=headers).json()
    assert job_ai["parser_engine"] == "gemini"
    assert job_ai["fallback_reason"] is None

    prev_ai = client.get(f"/api/v1/menu-import/{job_id}/preview", headers=headers).json()
    assert prev_ai["summary"]["parser_engine"] == "gemini"
    all_names = [it["item_name"] for cat in prev_ai["categories"] for it in cat["items"]]
    assert all_names == ["Lamb Chops"]
