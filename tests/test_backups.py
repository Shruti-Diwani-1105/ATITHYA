from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from tests.conftest import get_auth_token
from backend.app.services import backup_service


def test_non_admin_forbidden_from_backups(client):
    cashier_token = get_auth_token(client, "cashier", "cash123")
    headers = {"Authorization": f"Bearer {cashier_token}"}

    assert client.get("/api/v1/backups/status", headers=headers).status_code == 403
    assert client.post("/api/v1/backups/run", headers=headers).status_code == 403
    assert client.put(
        "/api/v1/backups/config",
        json={"enabled": True, "frequency": "daily", "time_of_day": "02:00", "retention_days": 30},
        headers=headers,
    ).status_code == 403


def test_admin_backup_lifecycle_and_download(client, tmp_path, monkeypatch):
    cfg_file = tmp_path / "backup_config.json"
    backup_dir = tmp_path / "backups"
    monkeypatch.setenv("SMART_HOTEL_BACKUP_CONFIG", str(cfg_file))

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # 1. Configure schedule and custom backup directory
    cfg_res = client.put(
        "/api/v1/backups/config",
        json={
            "enabled": True,
            "frequency": "daily",
            "time_of_day": "03:30",
            "retention_days": 14,
            "backup_dir": str(backup_dir),
        },
        headers=headers,
    )
    assert cfg_res.status_code == 200, cfg_res.text
    cfg_body = cfg_res.json()
    assert cfg_body["enabled"] is True
    assert cfg_body["frequency"] == "daily"
    assert cfg_body["time_of_day"] == "03:30"
    assert cfg_body["retention_days"] == 14
    assert Path(cfg_body["backup_dir"]) == backup_dir

    # 2. Trigger immediate backup
    run_res = client.post("/api/v1/backups/run", headers=headers)
    assert run_res.status_code == 200, run_res.text
    run_body = run_res.json()
    assert run_body["status"] == "success"
    filename = run_body["filename"]
    assert filename.startswith("smart_hotel_backup_")
    assert filename.endswith(".db")
    assert run_body["size_bytes"] > 0

    # Verify the backup is a valid SQLite database
    backup_path = backup_dir / filename
    assert backup_path.exists()
    conn = sqlite3.connect(str(backup_path))
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    conn.close()
    assert "users" in tables

    # 3. Verify status lists the backup
    status_res = client.get("/api/v1/backups/status", headers=headers)
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["last_backup_status"] == "success"
    assert status_body["last_backup_file"] == filename
    assert any(b["filename"] == filename for b in status_body["backups"])

    # 4. Download the backup file
    dl_res = client.get(f"/api/v1/backups/download/{filename}", headers=headers)
    assert dl_res.status_code == 200
    assert len(dl_res.content) == run_body["size_bytes"]

    # 5. Path traversal or invalid filename rejected
    bad_res = client.get("/api/v1/backups/download/..%2Fsecret.db", headers=headers)
    assert bad_res.status_code in (400, 404)

    # 6. Delete the backup file
    del_res = client.delete(f"/api/v1/backups/{filename}", headers=headers)
    assert del_res.status_code == 200
    assert not backup_path.exists()


def test_backup_scheduler_due_logic(tmp_path, monkeypatch):
    cfg_file = tmp_path / "backup_config.json"
    monkeypatch.setenv("SMART_HOTEL_BACKUP_CONFIG", str(cfg_file))

    backup_service.update_backup_schedule(
        enabled=True,
        frequency="daily",
        time_of_day="02:00",
        retention_days=30,
        backup_dir=str(tmp_path / "backups"),
    )

    # Before 02:00 -> not due
    assert backup_service.is_backup_due(datetime(2026, 12, 27, 1, 59)) is False
    # At/after 02:00 with no prior backup -> due
    assert backup_service.is_backup_due(datetime(2026, 12, 27, 2, 0)) is True

    # Simulate a successful backup today at 02:01 -> not due again today
    cfg = backup_service.load_backup_config()
    cfg["last_backup_at"] = datetime(2026, 12, 27, 2, 1).isoformat(timespec="seconds")
    cfg["last_backup_status"] = "success"
    backup_service.save_backup_config(cfg)

    assert backup_service.is_backup_due(datetime(2026, 12, 27, 18, 0)) is False
    # Next day at 02:00 -> due again
    assert backup_service.is_backup_due(datetime(2026, 12, 28, 2, 0)) is True


def test_backup_frontend_assets_served(client):
    app_js = client.get("/js/app.js")
    api_js = client.get("/js/api.js")
    assert app_js.status_code == 200
    assert api_js.status_code == 200
    assert "data-backups" in app_js.text
    assert "renderDataBackupsView" in app_js.text
    assert "data-table" in app_js.text
    assert "getBackupStatus" in api_js.text
    assert "runBackupNow" in api_js.text
