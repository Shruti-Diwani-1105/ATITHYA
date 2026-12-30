from pathlib import Path
from backend.app.api.v1 import auth as auth_module
from backend.app.config import settings
from tests.conftest import get_auth_token


def test_non_admin_forbidden_from_upi_settings(client):
    assert client.get("/api/v1/auth/admin/upi").status_code == 401
    assert client.put(
        "/api/v1/auth/admin/upi",
        json={"upi_id": "hotel@okicici"},
    ).status_code == 401

    for username, password in [
        ("reception", "hotel123"),
        ("cashier", "cash123"),
        ("waiter1", "waiter123"),
        ("chef1", "chef123"),
    ]:
        token = get_auth_token(client, username, password)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/auth/admin/upi", headers=headers).status_code == 403
        assert client.put(
            "/api/v1/auth/admin/upi",
            headers=headers,
            json={"upi_id": "hotel@okicici"},
        ).status_code == 403


def test_admin_can_update_upi_id_and_generate_qr(client, tmp_path, monkeypatch):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Invalid UPI ID -> 422
    bad = client.put(
        "/api/v1/auth/admin/upi",
        headers=headers,
        json={"upi_id": "invalid-upi"},
    )
    assert bad.status_code == 422

    temp_env = tmp_path / ".env"
    temp_env.write_text('PROJECT_NAME="Smart Hotel"\n', encoding="utf-8")
    monkeypatch.setattr(auth_module, "_resolve_env_file_path", lambda: temp_env)

    orig_upi_id = settings.UPI_ID
    orig_payee = settings.UPI_PAYEE_NAME

    try:
        res = client.put(
            "/api/v1/auth/admin/upi",
            headers=headers,
            json={"upi_id": "adminhotel@okicici", "payee_name": "ROYAL PALACE"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["upi_id"] == "adminhotel@okicici"
        assert body["payee_name"] == "ROYAL PALACE"

        env_text = temp_env.read_text(encoding="utf-8")
        assert 'UPI_ID="adminhotel@okicici"' in env_text
        assert 'UPI_PAYEE_NAME="ROYAL PALACE"' in env_text

        get_res = client.get("/api/v1/auth/admin/upi", headers=headers)
        assert get_res.status_code == 200
        assert get_res.json()["upi_id"] == "adminhotel@okicici"

        # Cashier generating UPI QR should now automatically get the admin's UPI ID
        cashier_token = get_auth_token(client, "cashier", "cash123")
        qr_res = client.get(
            "/api/v1/billing/upi-qr?amount=250",
            headers={"Authorization": f"Bearer {cashier_token}"},
        )
        assert qr_res.status_code == 200
        qr_data = qr_res.json()
        assert qr_data["upi_id"] == "adminhotel@okicici"
        assert "pa=adminhotel@okicici" in qr_data["upi_uri"]
        assert "<svg" in qr_data["svg"]
    finally:
        settings.UPI_ID = orig_upi_id
        settings.UPI_PAYEE_NAME = orig_payee
        monkeypatch.setenv("UPI_ID", orig_upi_id)
        monkeypatch.setenv("UPI_PAYEE_NAME", orig_payee)


def test_admin_panel_frontend_hides_upi_settings_ui():
    root = Path(__file__).resolve().parent.parent
    app_js = (root / "desktop" / "frontend" / "js" / "app.js").read_text(encoding="utf-8")

    assert 'id: "upi-settings"' not in app_js
    assert 'case "upi-settings"' not in app_js


def test_receptionist_can_generate_upi_qr(client):
    rec_token = get_auth_token(client, "reception", "hotel123")
    res = client.get(
        "/api/v1/billing/upi-qr?amount=1000&note=Room%20Check-In%20Advance%20Deposit",
        headers={"Authorization": f"Bearer {rec_token}"},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["amount"] == "1000.00"
    assert "<svg" in data["svg"]
