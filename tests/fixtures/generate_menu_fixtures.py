import io
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

FIXTURES_DIR = Path(__file__).resolve().parent / "menu_pdfs"


def _save_fixture(name: str, pdf_bytes: bytes, expected: dict) -> None:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    (FIXTURES_DIR / f"{name}.pdf").write_bytes(pdf_bytes)
    (FIXTURES_DIR / f"{name}.expected.json").write_text(
        json.dumps(expected, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def build_01_single_column_indian() -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 790, "STARTERS")
    c.setFont("Helvetica", 11)
    c.drawString(50, 765, "Paneer Tikka ............................ 220")
    c.drawString(50, 745, "Hara Bhara Kebab .................... Rs. 180")
    c.drawString(50, 725, "Veg Manchurian ........................ INR 190")

    c.setFont("Helvetica-Bold", 15)
    c.drawString(50, 685, "MAIN COURSE")
    c.setFont("Helvetica", 11)
    c.drawString(50, 660, "Paneer Butter Masala ................ 280/-")
    c.drawString(50, 640, "Dal Makhani ........................... 240.00")
    c.drawString(50, 620, "Butter Roti ............................. 35")
    c.save()

    expected = {
        "categories": [
            {
                "name": "Starters",
                "items": [
                    {"name": "Paneer Tikka", "price": 220.0},
                    {"name": "Hara Bhara Kebab", "price": 180.0},
                    {"name": "Veg Manchurian", "price": 190.0},
                ],
            },
            {
                "name": "Main Course",
                "items": [
                    {"name": "Paneer Butter Masala", "price": 280.0},
                    {"name": "Dal Makhani", "price": 240.0},
                    {"name": "Butter Roti", "price": 35.0},
                ],
            },
        ]
    }
    _save_fixture("01_single_column_indian", buf.getvalue(), expected)


def build_02_two_column_menu() -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    # Left column
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, 780, "SOUPS")
    c.setFont("Helvetica", 11)
    c.drawString(40, 755, "Tomato Basil Soup")
    c.drawRightString(260, 755, "130")
    c.drawString(40, 735, "Sweet Corn Soup")
    c.drawRightString(260, 735, "140")
    c.drawString(40, 715, "Hot & Sour Soup")
    c.drawRightString(260, 715, "150")

    # Right column
    c.setFont("Helvetica-Bold", 14)
    c.drawString(320, 780, "BEVERAGES")
    c.setFont("Helvetica", 11)
    c.drawString(320, 755, "Fresh Lime Soda")
    c.drawRightString(545, 755, "90")
    c.drawString(320, 735, "Masala Chaas")
    c.drawRightString(545, 735, "70")
    c.drawString(320, 715, "Mango Lassi")
    c.drawRightString(545, 715, "120")
    c.save()

    expected = {
        "categories": [
            {
                "name": "Soups",
                "items": [
                    {"name": "Tomato Basil Soup", "price": 130.0},
                    {"name": "Sweet Corn Soup", "price": 140.0},
                    {"name": "Hot & Sour Soup", "price": 150.0},
                ],
            },
            {
                "name": "Beverages",
                "items": [
                    {"name": "Fresh Lime Soda", "price": 90.0},
                    {"name": "Masala Chaas", "price": 70.0},
                    {"name": "Mango Lassi", "price": 120.0},
                ],
            },
        ]
    }
    _save_fixture("02_two_column_menu", buf.getvalue(), expected)


def build_03_three_column_menu() -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    # Col 1
    c.setFont("Helvetica-Bold", 13)
    c.drawString(30, 780, "SOUTH INDIAN")
    c.setFont("Helvetica", 10)
    c.drawString(30, 755, "Masala Dosa 160")
    c.drawString(30, 735, "Idli Sambar 100")
    c.drawString(30, 715, "Medu Vada 110")

    # Col 2
    c.setFont("Helvetica-Bold", 13)
    c.drawString(215, 780, "CHINESE")
    c.setFont("Helvetica", 10)
    c.drawString(215, 755, "Hakka Noodles 210")
    c.drawString(215, 735, "Fried Rice 200")
    c.drawString(215, 715, "Chilli Paneer 240")

    # Col 3
    c.setFont("Helvetica-Bold", 13)
    c.drawString(405, 780, "DESSERTS")
    c.setFont("Helvetica", 10)
    c.drawString(405, 755, "Gulab Jamun 90")
    c.drawString(405, 735, "Rasmalai 120")
    c.drawString(405, 715, "Kesar Kulfi 110")
    c.save()

    expected = {
        "categories": [
            {
                "name": "South Indian",
                "items": [
                    {"name": "Masala Dosa", "price": 160.0},
                    {"name": "Idli Sambar", "price": 100.0},
                    {"name": "Medu Vada", "price": 110.0},
                ],
            },
            {
                "name": "Chinese",
                "items": [
                    {"name": "Hakka Noodles", "price": 210.0},
                    {"name": "Fried Rice", "price": 200.0},
                    {"name": "Chilli Paneer", "price": 240.0},
                ],
            },
            {
                "name": "Desserts",
                "items": [
                    {"name": "Gulab Jamun", "price": 90.0},
                    {"name": "Rasmalai", "price": 120.0},
                    {"name": "Kesar Kulfi", "price": 110.0},
                ],
            },
        ]
    }
    _save_fixture("03_three_column_menu", buf.getvalue(), expected)


def build_04_descriptions_and_missing_prices() -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, 780, "PUNJABI SPECIALS")
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, 750, "PANEER TIKKA")
    c.setFont("Helvetica", 10)
    c.drawString(50, 735, "Fresh paneer marinated with spices and grilled.")
    c.drawString(50, 720, "Rs. 220")

    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, 690, "DAL TADKA")
    c.setFont("Helvetica", 10)
    c.drawString(50, 675, "Slow-cooked yellow lentils tempered with cumin and garlic.")
    c.drawString(50, 660, "190")

    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, 630, "Chef Special Thali")
    c.save()

    expected = {
        "categories": [
            {
                "name": "Punjabi Specials",
                "items": [
                    {
                        "name": "PANEER TIKKA",
                        "description": "Fresh paneer marinated with spices and grilled.",
                        "price": 220.0,
                    },
                    {
                        "name": "DAL TADKA",
                        "description": "Slow-cooked yellow lentils tempered with cumin and garlic.",
                        "price": 190.0,
                    },
                    {
                        "name": "Chef Special Thali",
                        "price": None,
                        "missing_price": True,
                    },
                ],
            }
        ]
    }
    _save_fixture("04_descriptions_and_missing_prices", buf.getvalue(), expected)


def build_05_variants_menu() -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, 780, "BEVERAGES")
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, 750, "Cold Coffee")
    c.setFont("Helvetica", 10)
    c.drawString(65, 735, "Regular - Rs. 100")
    c.drawString(65, 720, "Large - Rs. 150")

    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, 690, "Virgin Mojito   140")

    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, 650, "BIRYANI")
    c.setFont("Helvetica", 11)
    c.drawString(50, 625, "Hyderabadi Veg Biryani   Half 180 / Full 290")
    c.save()

    expected = {
        "categories": [
            {
                "name": "Beverages",
                "items": [
                    {
                        "name": "Cold Coffee",
                        "variants": [
                            {"variant_name": "Regular", "price": 100.0},
                            {"variant_name": "Large", "price": 150.0},
                        ],
                    },
                    {"name": "Virgin Mojito", "price": 140.0},
                ],
            },
            {
                "name": "Biryani",
                "items": [
                    {
                        "name": "Hyderabadi Veg Biryani",
                        "variants": [
                            {"variant_name": "Half", "price": 180.0},
                            {"variant_name": "Full", "price": 290.0},
                        ],
                    }
                ],
            },
        ]
    }
    _save_fixture("05_variants_menu", buf.getvalue(), expected)


def build_06_table_based_menu() -> None:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    data = [
        ["Dish", "Half", "Full"],
        ["CHINESE STARTERS", "", ""],
        ["Veg Crispy", "150", "240"],
        ["Paneer Chilli", "170", "270"],
        ["Chicken Lollipop", "190", "310"],
    ]
    tbl = Table(data, colWidths=[220, 90, 90])
    tbl.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 1, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ]
        )
    )
    doc.build([tbl])

    expected = {
        "categories": [
            {
                "name": "Chinese Starters",
                "items": [
                    {
                        "name": "Veg Crispy",
                        "variants": [
                            {"variant_name": "Half", "price": 150.0},
                            {"variant_name": "Full", "price": 240.0},
                        ],
                    },
                    {
                        "name": "Paneer Chilli",
                        "variants": [
                            {"variant_name": "Half", "price": 170.0},
                            {"variant_name": "Full", "price": 270.0},
                        ],
                    },
                    {
                        "name": "Chicken Lollipop",
                        "variants": [
                            {"variant_name": "Half", "price": 190.0},
                            {"variant_name": "Full", "price": 310.0},
                        ],
                    },
                ],
            }
        ]
    }
    _save_fixture("06_table_based_menu", buf.getvalue(), expected)


def _render_text_image_pdf(lines: list[str]) -> bytes:
    img = Image.new("RGB", (1000, 600), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 30)
    except Exception:
        font = ImageFont.load_default()
    y = 40
    for line in lines:
        draw.text((50, y), line, fill="black", font=font)
        y += 55
    buf = io.BytesIO()
    img.save(buf, format="PDF")
    return buf.getvalue()


def build_07_scanned_menu() -> None:
    pdf_bytes = _render_text_image_pdf(
        [
            "GUJARATI THALI & SNACKS",
            "Khaman Dhokla   110",
            "Undhiyu Puri   260",
            "Methi Thepla   90",
        ]
    )
    expected = {
        "categories": [
            {
                "name": "Gujarati Thali & Snacks",
                "items": [
                    {"name": "Khaman Dhokla", "price": 110.0},
                    {"name": "Undhiyu Puri", "price": 260.0},
                    {"name": "Methi Thepla", "price": 90.0},
                ],
            }
        ]
    }
    _save_fixture("07_scanned_menu", pdf_bytes, expected)


def build_08_multipage_mixed_hybrid_and_duplicates() -> None:
    import fitz

    # Page 1 (digital)
    b1 = io.BytesIO()
    c1 = canvas.Canvas(b1, pagesize=A4)
    c1.setFont("Helvetica-Bold", 14)
    c1.drawString(50, 780, "TANDOOR")
    c1.setFont("Helvetica", 11)
    c1.drawString(50, 755, "Paneer Tikka   220")
    c1.drawString(50, 735, "Paneer Malai Tikka   260")
    c1.drawString(50, 715, "Paneer Achari Tikka   250")
    c1.save()

    # Page 2 (scanned image)
    p2_bytes = _render_text_image_pdf(
        [
            "SALADS",
            "Green Salad   90",
            "Kachumber Salad   110",
        ]
    )

    # Page 3 (digital with repeated category & duplicate variants of Paneer Tikka)
    b3 = io.BytesIO()
    c3 = canvas.Canvas(b3, pagesize=A4)
    c3.setFont("Helvetica-Bold", 14)
    c3.drawString(50, 780, "TANDOOR")
    c3.setFont("Helvetica", 11)
    c3.drawString(50, 755, "PANEER TIKKA   220")
    c3.drawString(50, 735, "Paneer-Tikka   220")
    c3.save()

    doc = fitz.open(stream=b1.getvalue(), filetype="pdf")
    d2 = fitz.open(stream=p2_bytes, filetype="pdf")
    d3 = fitz.open(stream=b3.getvalue(), filetype="pdf")
    doc.insert_pdf(d2)
    doc.insert_pdf(d3)
    merged = doc.tobytes()
    doc.close()
    d2.close()
    d3.close()

    expected = {
        "duplicate_group_names": ["Paneer Tikka", "PANEER TIKKA", "Paneer-Tikka"],
        "non_duplicate_names": ["Paneer Malai Tikka", "Paneer Achari Tikka"],
    }
    _save_fixture("08_multipage_mixed_hybrid", merged, expected)


if __name__ == "__main__":
    build_01_single_column_indian()
    build_02_two_column_menu()
    build_03_three_column_menu()
    build_04_descriptions_and_missing_prices()
    build_05_variants_menu()
    build_06_table_based_menu()
    build_07_scanned_menu()
    build_08_multipage_mixed_hybrid_and_duplicates()
    print("Generated all 8 menu PDF fixtures in", FIXTURES_DIR)
