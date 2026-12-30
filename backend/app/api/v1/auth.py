import calendar
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import smtplib
import sys
from typing import List, Optional, Union
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, func, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload
from backend.app.config import settings
from backend.app.database.init_db import init_db
from backend.app.database.session import SessionLocal, get_db, reconfigure_database
from backend.app.models.user import User, Role, PasswordResetToken
from backend.app.schemas.auth import (
    Token,
    TokenRefreshRequest,
    LoginRequest,
    RegisterRequest,
    UserResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    VerifyResetOtpRequest,
    VerifyResetOtpResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    AdminCredentialsUpdateRequest,
    AdminCredentialsUpdateResponse,
    DatabaseConfigResponse,
    DatabaseConfigUpdateRequest,
    UpiSettingsResponse,
    UpiSettingsUpdateRequest,
    LicenseStatusResponse,
    LicenseRenewRequest,
    VendorLoginResponse,
    VendorOtpVerifyRequest,
    VendorAuthTokenResponse,
)
from backend.app.auth.security import get_password_hash, verify_password, create_access_token, create_refresh_token, decode_token
from backend.app.api.deps import get_current_user, RequireRoles, oauth2_scheme

router = APIRouter(prefix="/auth", tags=["Authentication"])

@router.post("/register", response_model=Token, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    existing_username = db.query(User).filter(
        func.lower(User.username) == payload.username.lower()
    ).first()
    if existing_username:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username is already taken",
        )

    existing_email = db.query(User).filter(
        func.lower(User.email) == payload.email.lower()
    ).first()
    if existing_email:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email address is already registered",
        )

    role = db.query(Role).filter(func.lower(Role.name) == payload.role_name.lower()).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Role '{payload.role_name}' does not exist",
        )

    user = User(
        username=payload.username,
        email=payload.email,
        hashed_password=get_password_hash(payload.password),
        full_name=payload.full_name,
        phone=payload.phone,
        is_active=True,
        role_id=role.id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    role_name = role.name
    access_token = create_access_token(subject=user.id, role=role_name)
    refresh_token = create_refresh_token(subject=user.id, role=role_name)

    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        role=role_name,
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
    )

MAX_RESET_ATTEMPTS = 5


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _find_user_by_identifier(db: Session, identifier: str) -> Optional[User]:
    cleaned = identifier.strip()
    return db.query(User).filter(
        (User.username == cleaned) | (func.lower(User.email) == cleaned.lower())
    ).first()


def _hash_reset_code(user_id: str, code: str) -> str:
    payload = f"{user_id}:{code}".encode("utf-8")
    key = settings.SECRET_KEY.encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _is_smtp_configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_USER and settings.SMTP_PASSWORD)


def _send_reset_email(recipient_email: str, full_name: str, code: str, expire_minutes: int) -> None:
    msg = EmailMessage()
    msg["Subject"] = f"{settings.BUSINESS_NAME} - Password Reset OTP"
    msg["From"] = settings.SMTP_FROM_EMAIL or settings.SMTP_USER
    msg["To"] = recipient_email
    msg.set_content(
        f"Hello {full_name},\n\n"
        f"Your password reset OTP code is: {code}\n\n"
        f"This code expires in {expire_minutes} minutes. "
        f"If you did not request a password reset, you can safely ignore this email.\n"
    )
    msg.add_alternative(
        f"""
        <div style="font-family:Segoe UI,Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;border:1px solid #E2E8F0;border-radius:10px;color:#0F172A;">
          <h2 style="margin:0 0 8px;color:#172B4D;">Password Reset OTP</h2>
          <p style="margin:0 0 16px;color:#475569;font-size:14px;">Hello {full_name},</p>
          <p style="margin:0 0 16px;color:#475569;font-size:14px;">
            Use the verification code below to reset your {settings.BUSINESS_NAME} password:
          </p>
          <div style="background:#EFF6FF;border:1px solid #BFDBFE;border-radius:8px;padding:14px;text-align:center;font-size:26px;font-weight:700;letter-spacing:6px;color:#1E3A8A;margin-bottom:16px;">
            {code}
          </div>
          <p style="margin:0;color:#64748B;font-size:12px;">
            This OTP expires in {expire_minutes} minutes. If you did not request this, you can safely ignore this email.
          </p>
        </div>
        """,
        subtype="html",
    )
    smtp_password = (settings.SMTP_PASSWORD or "").replace(" ", "")
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as server:
        if settings.SMTP_USE_TLS:
            server.starttls()
        server.login(settings.SMTP_USER, smtp_password)
        server.send_message(msg)


_vendor_otp_state: dict[str, dict] = {}
VENDOR_OTP_EXPIRE_MINUTES = 10


def _send_vendor_otp_email(recipient_email: str, code: str, expire_minutes: int) -> None:
    msg = EmailMessage()
    msg["Subject"] = f"{settings.BUSINESS_NAME} - Vendor Portal Login OTP"
    msg["From"] = settings.SMTP_FROM_EMAIL or settings.SMTP_USER
    msg["To"] = recipient_email
    msg.set_content(
        f"Hello,\n\n"
        f"Your Vendor License Portal login OTP code is: {code}\n\n"
        f"This code expires in {expire_minutes} minutes.\n"
    )
    msg.add_alternative(
        f"""
        <div style="font-family:Segoe UI,Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;border:1px solid #E2E8F0;border-radius:10px;color:#0F172A;">
          <h2 style="margin:0 0 8px;color:#172B4D;">Vendor Portal Login OTP</h2>
          <p style="margin:0 0 16px;color:#475569;font-size:14px;">
            Use the verification code below to access the {settings.BUSINESS_NAME} Renewal Panel:
          </p>
          <div style="background:#EFF6FF;border:1px solid #BFDBFE;border-radius:8px;padding:14px;text-align:center;font-size:26px;font-weight:700;letter-spacing:6px;color:#1E3A8A;margin-bottom:16px;">
            {code}
          </div>
          <p style="margin:0;color:#64748B;font-size:12px;">
            This OTP expires in {expire_minutes} minutes.
          </p>
        </div>
        """,
        subtype="html",
    )
    smtp_password = (settings.SMTP_PASSWORD or "").replace(" ", "")
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as server:
        if settings.SMTP_USE_TLS:
            server.starttls()
        server.login(settings.SMTP_USER, smtp_password)
        server.send_message(msg)


def require_vendor(token: str = Depends(oauth2_scheme)) -> str:
    payload = decode_token(token)
    if not payload or payload.get("type") != "access" or payload.get("role") != "vendor":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Vendor authentication required",
        )
    return str(payload.get("sub") or "")


@router.post("/login", response_model=Union[Token, VendorLoginResponse])
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    identifier = payload.username_or_email.strip()
    vendor_email = (os.environ.get("VENDOR_EMAIL") or settings.VENDOR_EMAIL or "").strip()
    vendor_password = os.environ.get("VENDOR_PASSWORD") or settings.VENDOR_PASSWORD or ""

    if vendor_email and identifier.lower() == vendor_email.lower():
        if not hmac.compare_digest(payload.password, vendor_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username/email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        code = f"{secrets.randbelow(1_000_000):06d}"
        now = _utc_now_naive()
        _vendor_otp_state[vendor_email.lower()] = {
            "code_hash": _hash_reset_code(vendor_email.lower(), code),
            "expires_at": now + timedelta(minutes=VENDOR_OTP_EXPIRE_MINUTES),
            "attempts": 0,
        }
        if not _is_smtp_configured():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Email delivery (SMTP) is not configured. Cannot send vendor login OTP.",
            )
        try:
            _send_vendor_otp_email(vendor_email, code, VENDOR_OTP_EXPIRE_MINUTES)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to send vendor login OTP email. Please check internet connection.",
            ) from exc
        return VendorLoginResponse(
            vendor_otp_required=True,
            message=f"A 6-digit OTP has been sent to {vendor_email}.",
            delivery_mode="email",
            expires_in_minutes=VENDOR_OTP_EXPIRE_MINUTES,
            otp_code=None,
        )

    user = _find_user_by_identifier(db, payload.username_or_email)

    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username/email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated. Contact administrator.",
        )

    role_name = user.role.name if user.role else "user"
    access_token = create_access_token(subject=user.id, role=role_name)
    refresh_token = create_refresh_token(subject=user.id, role=role_name)

    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        role=role_name,
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
    )

@router.post("/refresh", response_model=Token)
def refresh_token(payload: TokenRefreshRequest, db: Session = Depends(get_db)):
    decoded = decode_token(payload.refresh_token)
    if not decoded or decoded.get("type") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

    user_id = decoded.get("sub")
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")

    role_name = user.role.name if user.role else "user"
    new_access_token = create_access_token(subject=user.id, role=role_name)
    new_refresh_token = create_refresh_token(subject=user.id, role=role_name)

    return Token(
        access_token=new_access_token,
        refresh_token=new_refresh_token,
        role=role_name,
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
    )

@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(payload: ForgotPasswordRequest, db: Session = Depends(get_db)):
    user = _find_user_by_identifier(db, payload.email_or_username)
    expire_minutes = max(1, settings.PASSWORD_RESET_EXPIRE_MINUTES)
    smtp_enabled = _is_smtp_configured()
    delivery_mode = "email" if smtp_enabled else "local"

    if not user:
        return ForgotPasswordResponse(
            message="If an account matches that email or username, a reset code has been generated.",
            delivery_mode=delivery_mode,
            expires_in_minutes=expire_minutes,
            reset_code=None,
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated. Contact administrator.",
        )

    now = _utc_now_naive()
    # Invalidate any prior unused tokens for this user
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id,
        PasswordResetToken.used_at.is_(None),
    ).update({"used_at": now}, synchronize_session=False)

    code = f"{secrets.randbelow(1_000_000):06d}"
    reset_token = PasswordResetToken(
        user_id=user.id,
        code_hash=_hash_reset_code(user.id, code),
        expires_at=now + timedelta(minutes=expire_minutes),
        created_at=now,
        updated_at=now,
    )
    db.add(reset_token)
    db.commit()

    if smtp_enabled:
        try:
            _send_reset_email(user.email, user.full_name, code, expire_minutes)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to send password reset email. Please contact administrator.",
            ) from exc
        return ForgotPasswordResponse(
            message="A 6-digit verification code has been sent to your registered email address.",
            delivery_mode="email",
            expires_in_minutes=expire_minutes,
            reset_code=None,
        )

    return ForgotPasswordResponse(
        message="Email delivery is not configured on this terminal. Use the verification code below to reset your password.",
        delivery_mode="local",
        expires_in_minutes=expire_minutes,
        reset_code=code,
    )


def _validate_reset_token(db: Session, identifier: str, code: str) -> tuple[User, PasswordResetToken]:
    user = _find_user_by_identifier(db, identifier)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset code",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated. Contact administrator.",
        )

    token_row = (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .order_by(PasswordResetToken.created_at.desc())
        .first()
    )
    if not token_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset code",
        )

    now = _utc_now_naive()
    expires_at = token_row.expires_at
    if expires_at.tzinfo is not None:
        expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)

    if expires_at <= now or token_row.attempts >= MAX_RESET_ATTEMPTS:
        token_row.used_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset code has expired or exceeded maximum attempts. Please request a new code.",
        )

    expected_hash = _hash_reset_code(user.id, code)
    if not hmac.compare_digest(token_row.code_hash, expected_hash):
        token_row.attempts += 1
        if token_row.attempts >= MAX_RESET_ATTEMPTS:
            token_row.used_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset code",
        )

    return user, token_row


@router.post("/verify-reset-otp", response_model=VerifyResetOtpResponse)
def verify_reset_otp(payload: VerifyResetOtpRequest, db: Session = Depends(get_db)):
    _validate_reset_token(db, payload.email_or_username, payload.code)
    return VerifyResetOtpResponse(
        message="OTP verified. Please enter your new password.",
        verified=True,
    )


@router.post("/reset-password", response_model=ResetPasswordResponse)
def reset_password(payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    user, token_row = _validate_reset_token(db, payload.email_or_username, payload.code)
    token_row.used_at = _utc_now_naive()
    user.hashed_password = get_password_hash(payload.new_password)
    db.commit()

    return ResetPasswordResponse(
        message="Password has been reset successfully. You can now log in with your new password."
    )


@router.get("/me", response_model=UserResponse)
def get_current_user_profile(current_user: User = Depends(get_current_user)):
    return UserResponse(
        id=current_user.id,
        username=current_user.username,
        email=current_user.email,
        full_name=current_user.full_name,
        phone=current_user.phone,
        role=current_user.role.name if current_user.role else "user",
        is_active=current_user.is_active,
    )

@router.put("/admin/credentials", response_model=AdminCredentialsUpdateResponse)
def update_admin_credentials(
    payload: AdminCredentialsUpdateRequest,
    current_user: User = Depends(RequireRoles(["admin"])),
    db: Session = Depends(get_db),
):
    user = (
        db.query(User)
        .options(joinedload(User.role))
        .filter(User.id == current_user.id)
        .first()
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Admin user not found",
        )

    if not verify_password(payload.current_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    if payload.new_username is not None:
        existing_user = db.query(User).filter(
            User.id != user.id,
            func.lower(User.username) == payload.new_username.lower(),
        ).first()
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Username is already taken",
            )
        user.username = payload.new_username

    if payload.new_password is not None:
        user.hashed_password = get_password_hash(payload.new_password)

    db.commit()
    db.refresh(user)

    role_name = user.role.name if user.role else "admin"
    access_token = create_access_token(subject=user.id, role=role_name)
    refresh_token = create_refresh_token(subject=user.id, role=role_name)

    return AdminCredentialsUpdateResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        role=role_name,
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        message="Admin credentials updated successfully.",
    )


def _resolve_env_file_path() -> Path:
    """Resolve the writable .env file path for persisting DATABASE_URL."""
    if getattr(sys, "frozen", False):
        exe_env = Path(sys.executable).resolve().parent / ".env"
        if exe_env.is_file():
            return exe_env
        try:
            from desktop.app_paths import get_user_data_dir

            return get_user_data_dir() / ".env"
        except Exception:
            return exe_env
    return Path(__file__).resolve().parent.parent.parent.parent / ".env"


def _persist_env_vars(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append key=value pairs in the target .env file."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    formatted = {
        key: f'{key}="{value.replace(chr(34), chr(92) + chr(34))}"'
        for key, value in updates.items()
    }

    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    else:
        lines = []

    seen = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        matched_key = next((k for k in formatted if stripped.startswith(f"{k}=")), None)
        if matched_key:
            if matched_key not in seen:
                new_lines.append(formatted[matched_key])
                seen.add(matched_key)
        else:
            new_lines.append(line)

    for key, formatted_line in formatted.items():
        if key not in seen:
            new_lines.append(formatted_line)

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _parse_database_summary(database_url: str, env_path: Path, message: Optional[str] = None) -> DatabaseConfigResponse:
    """Extract non-secret database connection metadata from a SQLAlchemy URL."""
    try:
        parsed = make_url(database_url)
        dialect = parsed.get_backend_name()
        return DatabaseConfigResponse(
            dialect=dialect,
            host=parsed.host,
            port=parsed.port,
            database=parsed.database or "",
            username=parsed.username,
            has_password=bool(parsed.password),
            env_path=str(env_path),
            message=message,
        )
    except Exception:
        return DatabaseConfigResponse(
            dialect="unknown",
            database="",
            has_password=False,
            env_path=str(env_path),
            message=message,
        )


def _test_and_prepare_postgres(url_obj: URL) -> None:
    """Verify PostgreSQL connectivity with the supplied credentials, creating the DB if missing."""
    temp_engine = create_engine(url_obj, connect_args={"connect_timeout": 5}, pool_pre_ping=True)
    try:
        with temp_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return
    except Exception as exc:
        err_msg = str(exc)
        db_missing = f'database "{url_obj.database}" does not exist' in err_msg.lower()
        if not db_missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Could not connect to PostgreSQL: {err_msg}",
            ) from exc
    finally:
        temp_engine.dispose()

    # Target database doesn't exist yet: connect to 'postgres' maintenance DB and create it
    admin_url = url_obj.set(database="postgres")
    admin_engine = create_engine(
        admin_url,
        connect_args={"connect_timeout": 5},
        isolation_level="AUTOCOMMIT",
        pool_pre_ping=True,
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{url_obj.database}"'))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Connected to PostgreSQL server, but failed to create database '{url_obj.database}': {exc}",
        ) from exc
    finally:
        admin_engine.dispose()


@router.get("/admin/database", response_model=DatabaseConfigResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def get_database_config():
    env_path = _resolve_env_file_path()
    active_url = os.environ.get("DATABASE_URL") or settings.DATABASE_URL
    return _parse_database_summary(active_url, env_path)


@router.put("/admin/database", response_model=DatabaseConfigResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_database_config(payload: DatabaseConfigUpdateRequest):
    url_obj = URL.create(
        drivername="postgresql+psycopg2",
        username=payload.username,
        password=payload.password,
        host=payload.host,
        port=payload.port,
        database=payload.database,
    )

    _test_and_prepare_postgres(url_obj)

    rendered_url = url_obj.render_as_string(hide_password=False)
    env_path = _resolve_env_file_path()
    _persist_env_vars(env_path, {"DATABASE_URL": rendered_url})

    os.environ["DATABASE_URL"] = rendered_url
    settings.DATABASE_URL = rendered_url
    reconfigure_database(rendered_url)

    new_db = SessionLocal()
    try:
        init_db(new_db)
    finally:
        new_db.close()

    return _parse_database_summary(
        rendered_url,
        env_path,
        message=f"PostgreSQL database '{payload.database}' configured and connected successfully.",
    )


@router.get("/admin/upi", response_model=UpiSettingsResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def get_upi_settings():
    return UpiSettingsResponse(
        upi_id=settings.UPI_ID,
        payee_name=settings.UPI_PAYEE_NAME,
    )


@router.put("/admin/upi", response_model=UpiSettingsResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_upi_settings(payload: UpiSettingsUpdateRequest):
    next_upi_id = payload.upi_id
    next_payee_name = payload.payee_name or settings.UPI_PAYEE_NAME

    env_path = _resolve_env_file_path()
    _persist_env_vars(
        env_path,
        {
            "UPI_ID": next_upi_id,
            "UPI_PAYEE_NAME": next_payee_name,
        },
    )

    os.environ["UPI_ID"] = next_upi_id
    os.environ["UPI_PAYEE_NAME"] = next_payee_name
    settings.UPI_ID = next_upi_id
    settings.UPI_PAYEE_NAME = next_payee_name

    return UpiSettingsResponse(
        upi_id=next_upi_id,
        payee_name=next_payee_name,
        message=f"UPI ID updated to '{next_upi_id}'. Customers can now pay using this UPI ID.",
    )


def _parse_license_date(raw: Optional[str]) -> date:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return date(2027, 3, 31)


def _add_months(base: date, months: int) -> date:
    total_months = (base.month - 1) + months
    year = base.year + (total_months // 12)
    month = (total_months % 12) + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _build_license_status(expiry_str: str, message: Optional[str] = None) -> LicenseStatusResponse:
    expiry = _parse_license_date(expiry_str)
    days_remaining = (expiry - date.today()).days
    is_expired = days_remaining < 0
    if is_expired:
        license_state = "expired"
    elif days_remaining <= 30:
        license_state = "expiring_soon"
    else:
        license_state = "active"

    return LicenseStatusResponse(
        expiry_date=expiry.isoformat(),
        expiry_display=expiry.strftime("%d/%m/%Y"),
        days_remaining=days_remaining,
        status=license_state,
        is_expired=is_expired,
        message=message,
    )


@router.get("/license-status", response_model=LicenseStatusResponse)
def get_license_status():
    active_expiry = os.environ.get("LICENSE_EXPIRY_DATE") or settings.LICENSE_EXPIRY_DATE
    return _build_license_status(active_expiry)


@router.post("/vendor/verify-otp", response_model=VendorAuthTokenResponse)
def verify_vendor_login_otp(payload: VendorOtpVerifyRequest):
    vendor_email = (os.environ.get("VENDOR_EMAIL") or settings.VENDOR_EMAIL or "").strip().lower()
    if not vendor_email or payload.email != vendor_email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")

    entry = _vendor_otp_state.get(vendor_email)
    if not entry:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")

    now = _utc_now_naive()
    if entry["expires_at"] <= now or entry["attempts"] >= MAX_RESET_ATTEMPTS:
        _vendor_otp_state.pop(vendor_email, None)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OTP expired or exceeded maximum attempts")

    expected_hash = _hash_reset_code(vendor_email, payload.code)
    if not hmac.compare_digest(entry["code_hash"], expected_hash):
        entry["attempts"] += 1
        if entry["attempts"] >= MAX_RESET_ATTEMPTS:
            _vendor_otp_state.pop(vendor_email, None)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")

    _vendor_otp_state.pop(vendor_email, None)
    vendor_token = create_access_token(
        subject=vendor_email,
        role="vendor",
        expires_delta=timedelta(minutes=30),
    )
    active_expiry = os.environ.get("LICENSE_EXPIRY_DATE") or settings.LICENSE_EXPIRY_DATE
    return VendorAuthTokenResponse(
        vendor_token=vendor_token,
        license_status=_build_license_status(active_expiry),
        message="Vendor OTP verified.",
    )


@router.put("/vendor/license/renew", response_model=LicenseStatusResponse)
def renew_license_by_vendor(
    payload: LicenseRenewRequest,
    vendor_email: str = Depends(require_vendor),
):
    current_expiry = _parse_license_date(os.environ.get("LICENSE_EXPIRY_DATE") or settings.LICENSE_EXPIRY_DATE)
    if payload.new_expiry_date:
        target_date = date.fromisoformat(payload.new_expiry_date)
    else:
        base_date = max(current_expiry, date.today())
        target_date = _add_months(base_date, payload.extend_months or 12)

    if target_date <= date.today():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New last date must be in the future",
        )

    iso_date = target_date.isoformat()
    env_path = _resolve_env_file_path()
    _persist_env_vars(env_path, {"LICENSE_EXPIRY_DATE": iso_date})

    os.environ["LICENSE_EXPIRY_DATE"] = iso_date
    settings.LICENSE_EXPIRY_DATE = iso_date

    return _build_license_status(
        iso_date,
        message=f"License renewed successfully. New last date: {target_date.strftime('%d/%m/%Y')}.",
    )


@router.get("/users", response_model=List[UserResponse], dependencies=[Depends(RequireRoles(["admin"]))])
def list_users(db: Session = Depends(get_db)):
    users = (
        db.query(User)
        .options(joinedload(User.role))
        .order_by(User.full_name.asc())
        .all()
    )
    return [
        UserResponse(
            id=u.id,
            username=u.username,
            email=u.email,
            full_name=u.full_name,
            phone=u.phone,
            role=u.role.name if u.role else "user",
            is_active=u.is_active,
        )
        for u in users
    ]


class AdminUserUpdateRequest(BaseModel):
    full_name: str = Field(..., min_length=1, max_length=150)
    username: str = Field(..., min_length=2, max_length=80)
    email: str = Field(..., min_length=3, max_length=150)
    phone: Optional[str] = Field(default=None, max_length=25)
    role: str = Field(..., min_length=2, max_length=50)
    is_active: bool = True
    password: Optional[str] = Field(default=None, max_length=128)


@router.put("/users/{user_id}", response_model=UserResponse)
def update_user(
    user_id: str,
    payload: AdminUserUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequireRoles(["admin"])),
):
    user = db.query(User).options(joinedload(User.role)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Staff user not found.")

    next_username = payload.username.strip()
    next_email = payload.email.strip().lower()
    next_full_name = payload.full_name.strip()
    next_phone = payload.phone.strip() if payload.phone else None
    next_role_name = payload.role.strip().lower()

    if not next_full_name or not next_username or not next_email:
        raise HTTPException(status_code=400, detail="Full name, username, and email are required.")

    if user.id == current_user.id and not payload.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own active admin account.")

    role_obj = db.query(Role).filter(func.lower(Role.name) == next_role_name).first()
    if not role_obj:
        raise HTTPException(status_code=400, detail=f"Invalid role '{payload.role}'.")

    dup_username = db.query(User).filter(func.lower(User.username) == next_username.lower(), User.id != user.id).first()
    if dup_username:
        raise HTTPException(status_code=409, detail="Username is already taken by another user.")

    dup_email = db.query(User).filter(func.lower(User.email) == next_email, User.id != user.id).first()
    if dup_email:
        raise HTTPException(status_code=409, detail="Email is already in use by another user.")

    user.full_name = next_full_name
    user.username = next_username
    user.email = next_email
    user.phone = next_phone
    user.role_id = role_obj.id
    user.is_active = bool(payload.is_active)

    if payload.password and payload.password.strip():
        pwd = payload.password.strip()
        if len(pwd) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")
        user.hashed_password = get_password_hash(pwd)

    db.commit()
    db.refresh(user)
    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        role=role_obj.name,
        is_active=user.is_active,
    )


@router.delete("/users/{user_id}")
def delete_user(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequireRoles(["admin"])),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Staff user not found.")
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot remove your own currently logged-in admin account.")

    try:
        db.delete(user)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Cannot remove staff user with existing orders, invoices, or payments. Edit the user and set Status to INACTIVE instead.",
        )

    return {"message": f"Removed staff user '{user.username}'."}
