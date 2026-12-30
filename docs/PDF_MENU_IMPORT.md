# ATITHYA Hybrid PDF Menu Import Architecture

## Overview

ATITHYA's PDF Menu Import workflow extracts restaurant categories, dishes, descriptions, prices, variants, dietary tags, and metadata locally without external paid APIs or internet access. Extracted results are staged for Admin review in a split-pane PDF preview interface before being committed transactionally to production menu tables.

## Processing Pipeline

1. **PDF Validation** (`backend/app/services/menu_import/pdf_validator.py`)
   - Validates file extension/MIME type, `%PDF-` magic header, maximum file size (`MENU_IMPORT_MAX_FILE_SIZE_MB`), encryption/password protection, corruption, and non-zero page count.
2. **Per-Page Hybrid Detection** (`backend/app/services/menu_import/pipeline.py`)
   - **Digital Pages** (`digital_extractor.py`): Uses PyMuPDF (`fitz`) for text spans with coordinates, bounding boxes, font size, bold/italic flags, and `pdfplumber` for structured tables.
   - **Scanned Pages** (`ocr_extractor.py`): Renders pages via PyMuPDF, preprocesses with OpenCV (grayscale, upscaling, bilateral denoising, CLAHE contrast enhancement, Otsu + `minAreaRect` deskewing), and runs local Tesseract (`pytesseract`) with configurable language packs (`MENU_IMPORT_OCR_LANGUAGES`) or built-in Windows OCR fallback.
   - **Hybrid Pages**: Combines digital text and OCR when a page contains sparse digital text alongside large embedded images.
   - One failed page is isolated and recorded without halting extraction of remaining pages.
3. **Layout & Column Detection** (`backend/app/services/menu_import/layout_analyzer.py`)
   - Computes horizontal occupancy histograms to detect 1-, 2-, and 3-column gutters (ignoring right-aligned price columns), processes columns independently in reading order, and pairs dish names with right-aligned prices on the same baseline.
4. **Menu Parsing & Confidence Scoring** (`backend/app/services/menu_import/menu_parser.py`)
   - Scores category headings using font size ratio, bold formatting, vertical spacing, full-width banners, context, and category vocabulary.
   - Places uncertain uncategorized items into `Unclassified Items` for Admin review.
   - Separates descriptions from dish names, parses Indian price formats (`₹`, `Rs.`, `Rs`, `INR`, `/-`, decimals, commas), and associates inline or multi-line variants (`Regular`, `Large`, `Half`, `Full`, etc.) with the correct dish.
   - Computes evidence-based `name_confidence`, `price_confidence`, `category_confidence`, and overall `confidence`, plus validation flags (`missing_price`, `unclassified_category`, `possible_duplicate`).
5. **Duplicate Detection** (`backend/app/services/menu_import/duplicate_detector.py`)
   - Normalizes case and punctuation to flag possible duplicates (`Paneer Tikka`, `PANEER TIKKA`, `Paneer-Tikka`) while preserving distinct dishes (`Paneer Malai Tikka`, `Paneer Achari Tikka`).

## Database Tables

Defined in `backend/app/models/menu_import.py`:
- `menu_import_jobs`
- `menu_import_pages`
- `menu_import_categories`
- `menu_import_items`
- `menu_import_variants`

## API Endpoints (`/api/v1/menu-import`)

- `POST /api/v1/menu-import/upload` — Validate, store PDF (with configurable retention), and start background extraction.
- `GET /api/v1/menu-import/{job_id}` — Poll job & per-page processing progress.
- `GET /api/v1/menu-import/{job_id}/preview` — Retrieve editable category/item/variant tree, confidence summary, and flags.
- `GET /api/v1/menu-import/{job_id}/pdf` — Stream original PDF for the Admin split-pane preview.
- `PUT /api/v1/menu-import/{job_id}/categories` — Add, rename, reorder, or delete staged categories.
- `PUT /api/v1/menu-import/{job_id}/items/{item_id}` — Edit item fields, move categories, update variants, or merge duplicates.
- `POST /api/v1/menu-import/{job_id}/approve` — Transactionally transfer approved items/variants into `food_categories`, `menu_items`, and `menu_variants`.
- `POST /api/v1/menu-import/{job_id}/reject` — Reject import job.
- `POST /api/v1/menu-import/{job_id}/retry` — Retry extraction for a stored PDF.

*(Legacy `POST /api/v1/menu/import-pdf` is preserved and powered by the same hybrid pipeline.)*
