import os
from typing import List, Optional
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    PROJECT_NAME: str = "ATITHYA"
    API_V1_STR: str = "/api/v1"
    SECRET_KEY: str = os.getenv("SECRET_KEY", "smart-hotel-restaurant-jwt-production-secret-key-32bytes-min")
    ALGORITHM: str = "HS256"
    # None means sessions remain active until the user explicitly logs out
    ACCESS_TOKEN_EXPIRE_MINUTES: Optional[int] = None
    REFRESH_TOKEN_EXPIRE_DAYS: Optional[int] = None

    HOST: str = "0.0.0.0"
    PORT: int = 8000
    ALLOWED_ORIGINS: List[str] = ["*"]

    # Database configuration: defaults to local PostgreSQL, with fallback to SQLite for portable dev / tests
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL", 
        "sqlite:///./smart_hotel_dev.db"
    )

    # Hotel & Restaurant Profile
    BUSINESS_NAME: str = "Grand Imperial Hotel & Gourmet Restaurant"
    BUSINESS_ADDRESS: str = "108 Royal Heritage Boulevard, New Delhi, India"
    BUSINESS_PHONE: str = "+91 98765 43210"
    BUSINESS_EMAIL: str = "contact@grandimperialpalace.com"
    BUSINESS_GSTIN: str = "07AAAAA0000A1Z5"
    CURRENCY_CODE: str = "INR"
    CURRENCY_SYMBOL: str = "₹"
    UPI_ID: str = os.getenv("UPI_ID", "hotelthewhitepalace@upi")
    UPI_PAYEE_NAME: str = os.getenv("UPI_PAYEE_NAME", "HOTEL THE WHITE PALACE")
    LICENSE_EXPIRY_DATE: str = os.getenv("LICENSE_EXPIRY_DATE", "2027-03-31")
    VENDOR_EMAIL: str = os.getenv("VENDOR_EMAIL", "diwanishruti05@gmail.com")
    VENDOR_PASSWORD: str = os.getenv("VENDOR_PASSWORD", "shruti11011")

    # Password Reset / Optional SMTP Configuration
    SMTP_HOST: Optional[str] = os.getenv("SMTP_HOST", "smtp.gmail.com")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: Optional[str] = os.getenv("SMTP_USER", "smarthotelsystem2026@gmail.com")
    SMTP_PASSWORD: Optional[str] = os.getenv("SMTP_PASSWORD", "atnh oxmq pjfy qema")
    SMTP_FROM_EMAIL: Optional[str] = os.getenv("SMTP_FROM_EMAIL", "smarthotelsystem2026@gmail.com")
    SMTP_USE_TLS: bool = True
    PASSWORD_RESET_EXPIRE_MINUTES: int = 15

    # Default Tax Rates (in percent)
    RESTAURANT_CGST_RATE: float = 2.5
    RESTAURANT_SGST_RATE: float = 2.5
    HOTEL_ROOM_GST_RATE: float = 5.0  # 2.5% CGST + 2.5% SGST

    # PDF Menu Import & Gemini AI Parser Settings
    MENU_IMPORT_UPLOAD_DIR: str = os.getenv("MENU_IMPORT_UPLOAD_DIR", "uploads/menu_imports")
    MENU_IMPORT_MAX_FILE_SIZE_MB: int = int(os.getenv("MENU_IMPORT_MAX_FILE_SIZE_MB", "25"))
    MENU_IMPORT_RETENTION_DAYS: int = int(os.getenv("MENU_IMPORT_RETENTION_DAYS", "30"))
    MENU_IMPORT_OCR_LANGUAGES: str = os.getenv("MENU_IMPORT_OCR_LANGUAGES", "eng")
    MENU_IMPORT_OCR_WORKERS: int = int(os.getenv("MENU_IMPORT_OCR_WORKERS", "2"))
    TESSERACT_CMD: Optional[str] = os.getenv("TESSERACT_CMD", None)
    GEMINI_API_KEY: Optional[str] = os.getenv("GEMINI_API_KEY", None)
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    GEMINI_FALLBACK_MODELS: str = os.getenv(
        "GEMINI_FALLBACK_MODELS",
        "gemini-3.1-flash-lite-preview,gemini-3.5-flash-lite,gemini-3-flash-preview",
    )
    GEMINI_ENABLED: bool = os.getenv("GEMINI_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
    GEMINI_TIMEOUT_SECONDS: float = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "25.0"))
    GEMINI_MAX_CONCURRENT_PAGES: int = int(os.getenv("GEMINI_MAX_CONCURRENT_PAGES", "4"))

    class Config:
        case_sensitive = True
        env_file = ".env"
        extra = "ignore"

settings = Settings()
