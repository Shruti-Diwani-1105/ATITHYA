from pathlib import Path
from backend.app.api.v1 import auth as auth_module
from backend.app.config import settings
from tests.conftest import get_auth_token


def test_default_license_last_date_is_31_03_2027(client):
    res = client.get("/api/v1/auth/license-status")
    assert res.status_code == 200
    body = res.json()
    assert body["expiry_date"] == "2027-03-31"
    assert body["expiry_display"] == "31/03/2027"
    assert isinstance(body["days_remaining"], int)


def test_vendor_login_sends_otp_and_rejects_bad_password_or_otp(client, monkeypatch):
    # Wrong password for vendor email -> 401
    bad_pwd = client.post(
        "/api/v1/auth/login",
        json={"username_or_email": "diwanishruti05@gmail.com", "password": "wrongpassword"},
    )
    assert bad_pwd.status_code == 401

    sent_emails = []
    monkeypatch.setattr(auth_module, "_is_smtp_configured", lambda: True)
    monkeypatch.setattr(
        auth_module,
        "_send_vendor_otp_email",
        lambda recipient, code, expire_minutes: sent_emails.append((recipient, code, expire_minutes)),
    )

    login_res = client.post(
        "/api/v1/auth/login",
        json={"username_or_email": "diwanishruti05@gmail.com", "password": "shruti11011"},
    )
    assert login_res.status_code == 200
    body = login_res.json()
    assert body["vendor_otp_required"] is True
    assert body["delivery_mode"] == "email"
    assert body["otp_code"] is None
    assert len(sent_emails) == 1
    assert sent_emails[0][0] == "diwanishruti05@gmail.com"
    otp_code = sent_emails[0][1]
    assert len(otp_code) == 6 and otp_code.isdigit()

    # Wrong OTP -> 400
    bad_otp = client.post(
        "/api/v1/auth/vendor/verify-otp",
        json={"email": "diwanishruti05@gmail.com", "code": "000000" if otp_code != "000000" else "111111"},
    )
    assert bad_otp.status_code == 400

    # Valid OTP -> returns vendor_token
    ok_otp = client.post(
        "/api/v1/auth/vendor/verify-otp",
        json={"email": "diwanishruti05@gmail.com", "code": otp_code},
    )
    assert ok_otp.status_code == 200
    assert ok_otp.json()["vendor_token"]


def test_expired_license_locks_software_and_vendor_otp_renew_unlocks_it(client, tmp_path, monkeypatch):
    temp_env = tmp_path / ".env"
    temp_env.write_text('PROJECT_NAME="Smart Hotel"\n', encoding="utf-8")
    monkeypatch.setattr(auth_module, "_resolve_env_file_path", lambda: temp_env)
    sent_otps = []
    monkeypatch.setattr(auth_module, "_is_smtp_configured", lambda: True)
    monkeypatch.setattr(
        auth_module,
        "_send_vendor_otp_email",
        lambda recipient, code, expire_minutes: sent_otps.append(code),
    )

    orig_expiry = settings.LICENSE_EXPIRY_DATE
    admin_token = get_auth_token(client, "admin", "admin123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Hotel admin token must NOT be allowed to renew
    assert client.put(
        "/api/v1/auth/vendor/license/renew",
        headers=admin_headers,
        json={"extend_months": 12},
    ).status_code == 403

    try:
        # Simulate expired license
        settings.LICENSE_EXPIRY_DATE = "2020-01-01"
        monkeypatch.setenv("LICENSE_EXPIRY_DATE", "2020-01-01")

        # Operational APIs are locked with 403
        locked_rooms = client.get("/api/v1/rooms/", headers=admin_headers)
        assert locked_rooms.status_code == 403
        assert "expired" in locked_rooms.json()["detail"].lower()

        # Vendor logs in even while software is expired
        login_res = client.post(
            "/api/v1/auth/login",
            json={"username_or_email": "diwanishruti05@gmail.com", "password": "shruti11011"},
        )
        assert login_res.status_code == 200
        assert login_res.json()["otp_code"] is None
        otp_code = sent_otps[-1]

        verify_res = client.post(
            "/api/v1/auth/vendor/verify-otp",
            json={"email": "diwanishruti05@gmail.com", "code": otp_code},
        )
        assert verify_res.status_code == 200
        vendor_headers = {"Authorization": f"Bearer {verify_res.json()['vendor_token']}"}

        # Past date rejected
        past_res = client.put(
            "/api/v1/auth/vendor/license/renew",
            headers=vendor_headers,
            json={"new_expiry_date": "2020-05-01"},
        )
        assert past_res.status_code == 400

        # Renew to future date -> unlocks software immediately
        renew_res = client.put(
            "/api/v1/auth/vendor/license/renew",
            headers=vendor_headers,
            json={"new_expiry_date": "2028-03-31"},
        )
        assert renew_res.status_code == 200
        assert renew_res.json()["expiry_display"] == "31/03/2028"
        assert renew_res.json()["is_expired"] is False
        assert 'LICENSE_EXPIRY_DATE="2028-03-31"' in temp_env.read_text(encoding="utf-8")

        unlocked_tables = client.get("/api/v1/tables/", headers=admin_headers)
        assert unlocked_tables.status_code == 200
    finally:
        settings.LICENSE_EXPIRY_DATE = orig_expiry
        monkeypatch.setenv("LICENSE_EXPIRY_DATE", orig_expiry)


def test_login_screen_hides_vendor_link_and_supports_otp_panel():
    root = Path(__file__).resolve().parent.parent
    api_js = (root / "desktop" / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
    app_js = (root / "desktop" / "frontend" / "js" / "app.js").read_text(encoding="utf-8")

    # No visible vendor portal link on login/lock screen
    assert "Vendor License Portal" not in app_js
    assert "Vendor Renewal Portal" not in app_js
    assert "license-renew" not in app_js

    # OTP + Vendor Renew Panel integrated into login flow
    assert "verifyVendorOtp(" in api_js
    assert "renewVendorLicense(" in api_js
    assert "renderVendorOtpStep" in app_js
    assert "renderVendorRenewPanel" in app_js
