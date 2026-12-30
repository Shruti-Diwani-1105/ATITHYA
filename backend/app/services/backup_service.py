import asyncio
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy.engine.url import make_url

from backend.app.config import settings
from backend.app.database import session as db_session


def _get_app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent.parent


DEFAULT_CONFIG_PATH = _get_app_root() / "backup_config.json"
DEFAULT_BACKUP_DIR = _get_app_root() / getattr(settings, "BACKUP_DIR", "backups")

_backup_lock = threading.Lock()
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def get_config_path() -> Path:
    return Path(os.getenv("SMART_HOTEL_BACKUP_CONFIG", str(DEFAULT_CONFIG_PATH)))


def _default_config() -> Dict[str, Any]:
    return {
        "enabled": True,
        "frequency": "daily",
        "time_of_day": "02:00",
        "retention_days": 30,
        "backup_dir": str(DEFAULT_BACKUP_DIR),
        "last_backup_at": None,
        "last_backup_status": None,
        "last_backup_file": None,
        "last_backup_error": None,
    }


def load_backup_config() -> Dict[str, Any]:
    """Load persisted backup configuration and state, falling back to defaults."""
    cfg = _default_config()
    cfg_path = get_config_path()
    if cfg_path.exists():
        try:
            with cfg_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in cfg})
        except Exception:
            pass
    return cfg


def save_backup_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Persist backup configuration and state atomically."""
    cfg_path = get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    tmp_path.replace(cfg_path)
    return cfg


def update_backup_schedule(
    enabled: bool,
    frequency: str,
    time_of_day: str,
    retention_days: int,
    backup_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate and update the recurring backup schedule."""
    freq = frequency.lower().strip()
    if freq not in {"hourly", "daily", "weekly"}:
        raise ValueError("Frequency must be 'hourly', 'daily', or 'weekly'.")
    if not _TIME_RE.match(time_of_day.strip()):
        raise ValueError("time_of_day must be in 24-hour HH:MM format (e.g. '02:00').")
    if retention_days < 1 or retention_days > 365:
        raise ValueError("retention_days must be between 1 and 365.")

    with _backup_lock:
        cfg = load_backup_config()
        cfg["enabled"] = bool(enabled)
        cfg["frequency"] = freq
        cfg["time_of_day"] = time_of_day.strip()
        cfg["retention_days"] = int(retention_days)
        if backup_dir is not None and backup_dir.strip():
            target_dir = Path(backup_dir.strip()).expanduser()
            target_dir.mkdir(parents=True, exist_ok=True)
            cfg["backup_dir"] = str(target_dir)
        return save_backup_config(cfg)


def _get_active_db_url():
    if db_session.engine is not None:
        return db_session.engine.url
    return make_url(settings.DATABASE_URL)


def _find_pg_dump() -> Optional[str]:
    found = shutil.which("pg_dump")
    if found:
        return found
    if os.name == "nt":
        candidates = sorted(
            glob.glob(r"C:\Program Files\PostgreSQL\*\bin\pg_dump.exe"),
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return None


def _backup_sqlite(db_url, dest_dir: Path, timestamp: str) -> Path:
    db_path_str = db_url.database
    if not db_path_str or db_path_str == ":memory:":
        raise RuntimeError("Cannot back up an in-memory SQLite database.")
    src_path = Path(db_path_str)
    if not src_path.is_absolute():
        src_path = (_get_app_root() / src_path).resolve()
    if not src_path.exists():
        raise FileNotFoundError(f"SQLite database file not found: {src_path}")

    dest_file = dest_dir / f"smart_hotel_backup_{timestamp}.db"
    src_conn = sqlite3.connect(str(src_path))
    try:
        dst_conn = sqlite3.connect(str(dest_file))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    return dest_file


def _backup_postgres(db_url, dest_dir: Path, timestamp: str) -> Path:
    pg_dump = _find_pg_dump()
    if not pg_dump:
        raise RuntimeError(
            "pg_dump executable not found. Install PostgreSQL client tools or add PostgreSQL bin/ to PATH."
        )

    dest_file = dest_dir / f"smart_hotel_backup_{timestamp}.dump"
    env = os.environ.copy()
    if db_url.password:
        env["PGPASSWORD"] = str(db_url.password)

    cmd = [
        pg_dump,
        "-h", db_url.host or "localhost",
        "-p", str(db_url.port or 5432),
        "-U", db_url.username or "postgres",
        "-F", "c",
        "-b",
        "-f", str(dest_file),
        db_url.database or "smart_hotel_db",
    ]
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        if dest_file.exists():
            dest_file.unlink(missing_ok=True)
        err_msg = (result.stderr or result.stdout or "pg_dump failed").strip()
        raise RuntimeError(f"PostgreSQL backup failed: {err_msg}")
    return dest_file


def _prune_old_backups(backup_dir: Path, retention_days: int) -> int:
    """Remove backups older than retention_days, always keeping at least the newest one."""
    files = sorted(
        [
            p for p in backup_dir.iterdir()
            if p.is_file() and p.name.startswith("smart_hotel_backup_") and p.suffix in {".db", ".dump"}
        ],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if len(files) <= 1:
        return 0

    cutoff = datetime.now() - timedelta(days=retention_days)
    removed = 0
    for f in files[1:]:
        mtime = datetime.fromtimestamp(f.stat().st_mtime)
        if mtime < cutoff:
            f.unlink(missing_ok=True)
            removed += 1
    return removed


def run_backup() -> Dict[str, Any]:
    """Execute a synchronous database backup and update persisted state."""
    with _backup_lock:
        cfg = load_backup_config()
        backup_dir = Path(cfg["backup_dir"]).expanduser()
        backup_dir.mkdir(parents=True, exist_ok=True)

        now = datetime.now()
        timestamp = now.strftime("%Y%m%d_%H%M%S")
        db_url = _get_active_db_url()
        dialect = db_url.get_backend_name()

        try:
            if dialect == "sqlite":
                dest_file = _backup_sqlite(db_url, backup_dir, timestamp)
            elif dialect.startswith("postgresql"):
                dest_file = _backup_postgres(db_url, backup_dir, timestamp)
            else:
                raise RuntimeError(f"Unsupported database dialect for backup: {dialect}")

            pruned = _prune_old_backups(backup_dir, int(cfg.get("retention_days", 30)))
            cfg["last_backup_at"] = now.isoformat(timespec="seconds")
            cfg["last_backup_status"] = "success"
            cfg["last_backup_file"] = dest_file.name
            cfg["last_backup_error"] = None
            save_backup_config(cfg)

            stat = dest_file.stat()
            return {
                "status": "success",
                "filename": dest_file.name,
                "size_bytes": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "pruned_count": pruned,
                "dialect": dialect,
            }
        except Exception as exc:
            cfg["last_backup_at"] = now.isoformat(timespec="seconds")
            cfg["last_backup_status"] = "failed"
            cfg["last_backup_error"] = str(exc)
            save_backup_config(cfg)
            raise


def list_backups() -> List[Dict[str, Any]]:
    """Return available backup files sorted newest first."""
    cfg = load_backup_config()
    backup_dir = Path(cfg["backup_dir"]).expanduser()
    if not backup_dir.exists():
        return []

    items = []
    for p in backup_dir.iterdir():
        if p.is_file() and p.name.startswith("smart_hotel_backup_") and p.suffix in {".db", ".dump"}:
            stat = p.stat()
            items.append({
                "filename": p.name,
                "size_bytes": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "_mtime": stat.st_mtime,
            })
    items.sort(key=lambda x: x["_mtime"], reverse=True)
    for item in items:
        item.pop("_mtime", None)
    return items


def get_backup_file_path(filename: str) -> Path:
    """Resolve and validate a backup filename inside the configured backup directory."""
    if not filename or Path(filename).name != filename:
        raise ValueError("Invalid backup filename.")
    if not filename.startswith("smart_hotel_backup_") or Path(filename).suffix not in {".db", ".dump"}:
        raise ValueError("Invalid backup file type.")

    cfg = load_backup_config()
    backup_dir = Path(cfg["backup_dir"]).expanduser().resolve()
    target = (backup_dir / filename).resolve()
    if target.parent != backup_dir or not target.exists():
        raise FileNotFoundError("Backup file not found.")
    return target


def delete_backup(filename: str) -> None:
    """Delete a specific backup file after validating its path."""
    target = get_backup_file_path(filename)
    target.unlink()


def get_backup_status() -> Dict[str, Any]:
    """Return full backup configuration, last run status, active DB dialect, and file list."""
    cfg = load_backup_config()
    db_url = _get_active_db_url()
    return {
        **cfg,
        "dialect": db_url.get_backend_name(),
        "backups": list_backups(),
    }


def is_backup_due(now: Optional[datetime] = None) -> bool:
    """Check whether an automatic backup should run at `now`."""
    cfg = load_backup_config()
    if not cfg.get("enabled"):
        return False

    now = now or datetime.now()
    freq = cfg.get("frequency", "daily")
    time_of_day = cfg.get("time_of_day", "02:00")

    last_at_raw = cfg.get("last_backup_at")
    last_dt: Optional[datetime] = None
    if last_at_raw and cfg.get("last_backup_status") == "success":
        try:
            last_dt = datetime.fromisoformat(last_at_raw)
        except ValueError:
            last_dt = None

    if freq == "hourly":
        if last_dt is None:
            return True
        return (now - last_dt) >= timedelta(hours=1)

    # For daily and weekly, wait until the configured HH:MM has been reached today
    if now.strftime("%H:%M") < time_of_day:
        return False

    if last_dt is None:
        return True

    if freq == "daily":
        return last_dt.date() < now.date()
    if freq == "weekly":
        return (now.date() - last_dt.date()).days >= 7

    return False


async def backup_scheduler_loop(stop_event: asyncio.Event, poll_seconds: int = 60) -> None:
    """Background loop that triggers scheduled backups when due."""
    while not stop_event.is_set():
        try:
            if is_backup_due():
                await asyncio.to_thread(run_backup)
        except Exception:
            # Errors are recorded in backup_config.json by run_backup()
            pass

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_seconds)
        except asyncio.TimeoutError:
            continue
