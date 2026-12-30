from pathlib import Path
from unittest.mock import patch
from backend.app.api.v1 import auth as auth_module
from backend.app.config import settings
from backend.app.database.session import reconfigure_database
from tests.conftest import get_auth_token


def test_non_admin_forbidden_from_database_config(client):
    assert client.get("/api/v1/auth/admin/database").status_code == 401
    assert client.put(
        "/api/v1/auth/admin/database",
        json={"username": "postgres", "password": "secret"},
    ).status_code == 401

    for username, password in [
        ("reception", "hotel123"),
        ("cashier", "cash123"),
        ("waiter1", "waiter123"),
        ("chef1", "chef123"),
    ]:
        token = get_auth_token(client, username, password)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/auth/admin/database", headers=headers).status_code == 403
        assert client.put(
            "/api/v1/auth/admin/database",
            headers=headers,
            json={"username": "postgres", "password": "secret"},
        ).status_code == 403


def test_admin_get_database_config_and_validation(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    res = client.get("/api/v1/auth/admin/database", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert "dialect" in body
    assert "database" in body
    assert "env_path" in body
    assert "password" not in body

    # Invalid port -> 422
    bad_port = client.put(
        "/api/v1/auth/admin/database",
        headers=headers,
        json={"host": "localhost", "port": 70000, "database": "smart_hotel_db", "username": "postgres", "password": "pw"},
    )
    assert bad_port.status_code == 422

    # Invalid database name -> 422
    bad_db = client.put(
        "/api/v1/auth/admin/database",
        headers=headers,
        json={"host": "localhost", "port": 5432, "database": "bad db!", "username": "postgres", "password": "pw"},
    )
    assert bad_db.status_code == 422

    # Empty username -> 422
    bad_user = client.put(
        "/api/v1/auth/admin/database",
        headers=headers,
        json={"host": "localhost", "port": 5432, "database": "smart_hotel_db", "username": "  ", "password": "pw"},
    )
    assert bad_user.status_code == 422


def test_admin_update_database_config_persists_env_and_reconfigures(client, tmp_path, monkeypatch):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    temp_env = tmp_path / ".env"
    temp_env.write_text('PROJECT_NAME="Smart Hotel"\nDATABASE_URL="sqlite:///./old.db"\n', encoding="utf-8")

    orig_url = settings.DATABASE_URL
    monkeypatch.setattr(auth_module, "_resolve_env_file_path", lambda: temp_env)
    monkeypatch.setattr(auth_module, "_test_and_prepare_postgres", lambda url_obj: None)

    reconfigured_urls = []
    monkeypatch.setattr(auth_module, "reconfigure_database", lambda url: reconfigured_urls.append(url))
    monkeypatch.setattr(auth_module, "init_db", lambda db: None)

    try:
        res = client.put(
            "/api/v1/auth/admin/database",
            headers=headers,
            json={
                "host": "127.0.0.1",
                "port": 5433,
                "database": "hotel_prod",
                "username": "hotel_admin",
                "password": "P@ss:word/123",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["dialect"] == "postgresql"
        assert body["host"] == "127.0.0.1"
        assert body["port"] == 5433
        assert body["database"] == "hotel_prod"
        assert body["username"] == "hotel_admin"
        assert body["has_password"] is True
        assert "P@ss:word/123" not in str(body)

        env_text = temp_env.read_text(encoding="utf-8")
        assert 'PROJECT_NAME="Smart Hotel"' in env_text
        assert "postgresql+psycopg2://hotel_admin:" in env_text
        assert "@127.0.0.1:5433/hotel_prod" in env_text
        assert len(reconfigured_urls) == 1
    finally:
        settings.DATABASE_URL = orig_url
        monkeypatch.setenv("DATABASE_URL", orig_url)
        reconfigure_database(orig_url)


def test_admin_panel_frontend_has_database_config_ui():
    root = Path(__file__).resolve().parent.parent
    api_js = (root / "desktop" / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
    app_js = (root / "desktop" / "frontend" / "js" / "app.js").read_text(encoding="utf-8")

    assert "getDatabaseConfig()" in api_js
    assert "updateDatabaseConfig(" in api_js
    assert '"/auth/admin/database"' in api_js
    assert "showDatabaseConfigModal" in app_js
    assert "renderDatabaseConfigView" in app_js
    assert "database-config" in app_js
    assert "toggle-${prefix}-password" in app_js
    assert "Configure Database (PostgreSQL)" in app_js
