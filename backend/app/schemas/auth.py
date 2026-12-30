from datetime import date
import re
from typing import Optional
from pydantic import BaseModel, field_validator, model_validator

ALLOWED_REGISTER_ROLES = ("receptionist", "cashier", "waiter", "chef")


def validate_username_format(username: str) -> str:
    """Validate that a username meets format and length requirements."""
    cleaned = username.strip()
    if not re.match(r"^[a-zA-Z0-9_.-]{3,50}$", cleaned):
        raise ValueError("Username must be 3-50 characters and contain only letters, numbers, '.', '-', or '_'")
    return cleaned


def validate_password_strength(password: str) -> str:
    """Validate that a password meets complexity requirements."""
    missing = []
    if len(password) < 8:
        missing.append("8+ chars")
    if not re.search(r"[A-Z]", password):
        missing.append("Uppercase")
    if not re.search(r"[a-z]", password):
        missing.append("Lowercase")
    if not re.search(r"[0-9]", password):
        missing.append("Number")
    if missing:
        raise ValueError(f"Password must include: {', '.join(missing)}")
    return password

class Token(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    role: str
    user_id: str
    username: str
    full_name: str

class TokenRefreshRequest(BaseModel):
    refresh_token: str

class LoginRequest(BaseModel):
    username_or_email: str
    password: str

class UserCreate(BaseModel):
    username: str
    email: str
    password: str
    full_name: str
    phone: Optional[str] = None
    role_name: str  # admin, receptionist, cashier, waiter, chef

class RegisterRequest(BaseModel):
    full_name: str
    username: str
    email: str
    password: str
    phone: Optional[str] = None
    role_name: str = "receptionist"

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must be at least 2 characters long")
        return cleaned

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        return validate_username_format(v)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", cleaned):
            raise ValueError("Please enter a valid email address")
        return cleaned

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None

    @field_validator("role_name")
    @classmethod
    def validate_role_name(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in ALLOWED_REGISTER_ROLES:
            raise ValueError(f"Role must be one of: {', '.join(ALLOWED_REGISTER_ROLES)}")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        return validate_password_strength(v)


class ForgotPasswordRequest(BaseModel):
    email_or_username: str

    @field_validator("email_or_username")
    @classmethod
    def validate_identifier(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Please enter your email address or username")
        return cleaned


class ForgotPasswordResponse(BaseModel):
    message: str
    delivery_mode: str
    expires_in_minutes: int
    reset_code: Optional[str] = None


class VerifyResetOtpRequest(BaseModel):
    email_or_username: str
    code: str

    @field_validator("email_or_username")
    @classmethod
    def validate_identifier(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Please enter your email address or username")
        return cleaned

    @field_validator("code")
    @classmethod
    def validate_code(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.match(r"^\d{6}$", cleaned):
            raise ValueError("Reset code must be a 6-digit number")
        return cleaned


class VerifyResetOtpResponse(BaseModel):
    message: str
    verified: bool = True


class ResetPasswordRequest(BaseModel):
    email_or_username: str
    code: str
    new_password: str

    @field_validator("email_or_username")
    @classmethod
    def validate_identifier(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Please enter your email address or username")
        return cleaned

    @field_validator("code")
    @classmethod
    def validate_code(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.match(r"^\d{6}$", cleaned):
            raise ValueError("Reset code must be a 6-digit number")
        return cleaned

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        return validate_password_strength(v)


class ResetPasswordResponse(BaseModel):
    message: str

class AdminCredentialsUpdateRequest(BaseModel):
    current_password: str
    new_username: Optional[str] = None
    new_password: Optional[str] = None

    @field_validator("current_password")
    @classmethod
    def validate_current_password(cls, v: str) -> str:
        if not v:
            raise ValueError("Current password is required")
        return v

    @field_validator("new_username")
    @classmethod
    def validate_new_username(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        return validate_username_format(cleaned)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        return validate_password_strength(v)

    @model_validator(mode="after")
    def ensure_at_least_one_change(self) -> "AdminCredentialsUpdateRequest":
        if not self.new_username and not self.new_password:
            raise ValueError("Please provide a new username, a new password, or both")
        return self


class AdminCredentialsUpdateResponse(Token):
    message: str


class DatabaseConfigResponse(BaseModel):
    dialect: str
    host: Optional[str] = None
    port: Optional[int] = None
    database: str
    username: Optional[str] = None
    has_password: bool = False
    env_path: str
    message: Optional[str] = None


class DatabaseConfigUpdateRequest(BaseModel):
    host: str = "localhost"
    port: int = 5432
    database: str = "smart_hotel_db"
    username: str
    password: str

    @field_validator("host")
    @classmethod
    def validate_host(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("PostgreSQL host is required")
        return cleaned

    @field_validator("port")
    @classmethod
    def validate_port(cls, v: int) -> int:
        if v < 1 or v > 65535:
            raise ValueError("PostgreSQL port must be between 1 and 65535")
        return v

    @field_validator("database")
    @classmethod
    def validate_database(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.match(r"^[a-zA-Z0-9_-]{1,63}$", cleaned):
            raise ValueError("Database name must be 1-63 characters and contain only letters, numbers, '-', or '_'")
        return cleaned

    @field_validator("username")
    @classmethod
    def validate_db_username(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("PostgreSQL username is required")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_db_password(cls, v: str) -> str:
        if not v:
            raise ValueError("PostgreSQL password is required")
        return v


class UpiSettingsResponse(BaseModel):
    upi_id: str
    payee_name: str
    message: Optional[str] = None


class UpiSettingsUpdateRequest(BaseModel):
    upi_id: str
    payee_name: Optional[str] = None

    @field_validator("upi_id")
    @classmethod
    def validate_upi_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.match(r"^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$", cleaned):
            raise ValueError("Please enter a valid UPI ID (e.g. merchant@okicici)")
        return cleaned

    @field_validator("payee_name")
    @classmethod
    def validate_payee_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        if len(cleaned) > 100:
            raise ValueError("Payee name must be 100 characters or fewer")
        return cleaned


class LicenseStatusResponse(BaseModel):
    expiry_date: str
    expiry_display: str
    days_remaining: int
    status: str
    is_expired: bool
    message: Optional[str] = None


class VendorLoginResponse(BaseModel):
    vendor_otp_required: bool = True
    message: str
    delivery_mode: str
    expires_in_minutes: int
    otp_code: Optional[str] = None


class VendorOtpVerifyRequest(BaseModel):
    email: str
    code: str

    @field_validator("email")
    @classmethod
    def validate_vendor_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not cleaned:
            raise ValueError("Email is required")
        return cleaned

    @field_validator("code")
    @classmethod
    def validate_vendor_otp(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.match(r"^\d{6}$", cleaned):
            raise ValueError("OTP must be a 6-digit number")
        return cleaned


class VendorAuthTokenResponse(BaseModel):
    vendor_token: str
    license_status: LicenseStatusResponse
    message: str


class LicenseRenewRequest(BaseModel):
    new_expiry_date: Optional[str] = None
    extend_months: Optional[int] = None

    @field_validator("new_expiry_date")
    @classmethod
    def validate_new_expiry_date(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        try:
            date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("Expiry date must be in YYYY-MM-DD format") from exc
        return cleaned

    @field_validator("extend_months")
    @classmethod
    def validate_extend_months(cls, v: Optional[int]) -> Optional[int]:
        if v is None:
            return None
        if v < 1 or v > 120:
            raise ValueError("Extension duration must be between 1 and 120 months")
        return v

    @model_validator(mode="after")
    def ensure_renewal_target(self) -> "LicenseRenewRequest":
        if not self.new_expiry_date and not self.extend_months:
            raise ValueError("Provide either a new expiry date or extension months")
        return self


class UserResponse(BaseModel):
    id: str
    username: str
    email: str
    full_name: str
    phone: Optional[str] = None
    role: str
    is_active: bool

    class Config:
        from_attributes = True
