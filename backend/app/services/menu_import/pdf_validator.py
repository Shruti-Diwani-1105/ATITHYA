import fitz


class PDFValidationError(Exception):
    def __init__(self, message: str, code: str = "invalid_pdf"):
        super().__init__(message)
        self.message = message
        self.code = code


def validate_pdf_bytes(
    raw_bytes: bytes,
    filename: str = "menu.pdf",
    content_type: str | None = None,
    max_file_size_mb: int = 25,
) -> int:
    """Validate uploaded file bytes and return total page count."""
    if not raw_bytes:
        raise PDFValidationError("Uploaded PDF file is empty.", code="empty_file")

    max_bytes = max_file_size_mb * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        raise PDFValidationError(
            f"PDF exceeds maximum allowed size of {max_file_size_mb} MB.",
            code="file_too_large",
        )

    clean_name = (filename or "").strip().lower()
    has_pdf_magic = b"%PDF-" in raw_bytes[:1024]
    is_pdf_ext = clean_name.endswith(".pdf")
    is_pdf_mime = (content_type or "").lower() in ("application/pdf", "application/x-pdf")

    if not has_pdf_magic and not (is_pdf_ext or is_pdf_mime):
        raise PDFValidationError(
            "Unsupported file type. Please upload a valid PDF (.pdf) file.",
            code="unsupported_file",
        )

    if not has_pdf_magic:
        raise PDFValidationError(
            "File does not appear to be a valid PDF document (missing PDF header).",
            code="corrupted_pdf",
        )

    try:
        doc = fitz.open(stream=raw_bytes, filetype="pdf")
    except Exception as exc:
        raise PDFValidationError(
            f"Corrupted or unreadable PDF file: {exc}",
            code="corrupted_pdf",
        ) from exc

    try:
        if doc.needs_pass or doc.is_encrypted:
            raise PDFValidationError(
                "PDF is password-protected. Please unlock the PDF and upload again.",
                code="password_protected",
            )
        page_count = doc.page_count
        if page_count <= 0:
            raise PDFValidationError("PDF contains zero pages.", code="empty_pdf")
        return page_count
    finally:
        doc.close()
