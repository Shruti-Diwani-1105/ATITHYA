from pathlib import Path
from backend.app.auth.security import get_password_hash
from backend.app.database.session import SessionLocal
from backend.app.models.user import User
from tests.conftest import get_auth_token


def test_non_admin_cannot_update_admin_credentials(client):
    unauth = client.put(
        "/api/v1/auth/admin/credentials",
        json={"current_password": "admin123", "new_username": "hacked_admin"},
    )
    assert unauth.status_code == 401

    for username, password in [
        ("reception", "hotel123"),
        ("cashier", "cash123"),
        ("waiter1", "waiter123"),
        ("chef1", "chef123"),
    ]:
        token = get_auth_token(client, username, password)
        res = client.put(
            "/api/v1/auth/admin/credentials",
            headers={"Authorization": f"Bearer {token}"},
            json={"current_password": password, "new_username": f"{username}_new"},
        )
        assert res.status_code == 403


def test_admin_credentials_validation_and_conflicts(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Wrong current password -> 400
    wrong_pwd = client.put(
        "/api/v1/auth/admin/credentials",
        headers=headers,
        json={"current_password": "WrongPassword1", "new_username": "admin_new"},
    )
    assert wrong_pwd.status_code == 400
    assert "Current password is incorrect" in wrong_pwd.json()["detail"]

    # Neither username nor password provided -> 422
    empty_change = client.put(
        "/api/v1/auth/admin/credentials",
        headers=headers,
        json={"current_password": "admin123", "new_username": "   ", "new_password": ""},
    )
    assert empty_change.status_code == 422

    # Invalid username format -> 422
    bad_user = client.put(
        "/api/v1/auth/admin/credentials",
        headers=headers,
        json={"current_password": "admin123", "new_username": "a"},
    )
    assert bad_user.status_code == 422

    # Weak password -> 422
    weak_pwd = client.put(
        "/api/v1/auth/admin/credentials",
        headers=headers,
        json={"current_password": "admin123", "new_password": "weak"},
    )
    assert weak_pwd.status_code == 422

    # Username already taken by another user (case-insensitive) -> 409
    taken = client.put(
        "/api/v1/auth/admin/credentials",
        headers=headers,
        json={"current_password": "admin123", "new_username": "RECEPTION"},
    )
    assert taken.status_code == 409


def test_admin_can_change_username_and_password_and_login(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    try:
        # 1. Update both username and password
        res = client.put(
            "/api/v1/auth/admin/credentials",
            headers=headers,
            json={
                "current_password": "admin123",
                "new_username": "superadmin",
                "new_password": "NewAdminPassword1",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["username"] == "superadmin"
        assert body["role"] == "admin"
        assert body["access_token"]
        assert body["refresh_token"]

        # Old credentials should fail
        old_login = client.post(
            "/api/v1/auth/login",
            json={"username_or_email": "admin", "password": "admin123"},
        )
        assert old_login.status_code == 401

        # New credentials should succeed
        new_token = get_auth_token(client, "superadmin", "NewAdminPassword1")
        new_headers = {"Authorization": f"Bearer {new_token}"}

        # 2. Update username only (keep new password)
        res_user_only = client.put(
            "/api/v1/auth/admin/credentials",
            headers=new_headers,
            json={
                "current_password": "NewAdminPassword1",
                "new_username": "admin_updated",
            },
        )
        assert res_user_only.status_code == 200
        assert res_user_only.json()["username"] == "admin_updated"
        get_auth_token(client, "admin_updated", "NewAdminPassword1")
    finally:
        # Restore seeded admin credentials so other tests in the session remain unaffected
        db = SessionLocal()
        try:
            admin_user = db.query(User).filter(User.username.in_(["admin", "superadmin", "admin_updated"])).first()
            if admin_user:
                admin_user.username = "admin"
                admin_user.hashed_password = get_password_hash("admin123")
                db.commit()
        finally:
            db.close()


def test_admin_panel_frontend_has_credentials_change_ui():
    root = Path(__file__).resolve().parent.parent
    api_js = (root / "desktop" / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
    app_js = (root / "desktop" / "frontend" / "js" / "app.js").read_text(encoding="utf-8")

    assert "updateAdminCredentials(" in api_js
    assert '"/auth/admin/credentials"' in api_js
    assert "showAdminCredentialsModal" in app_js
    assert "renderAdminCredentialsView" in app_js
    assert "admin-credentials" in app_js
    assert "Change Admin Username &amp; Password" in app_js
