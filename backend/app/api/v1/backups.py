from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.app.api.deps import RequireRoles
from backend.app.models.user import User
from backend.app.services import backup_service

router = APIRouter(prefix="/backups", tags=["Backups"])


class BackupFileOut(BaseModel):
    filename: str
    size_bytes: int
    created_at: str


class BackupStatusOut(BaseModel):
    enabled: bool
    frequency: str
    time_of_day: str
    retention_days: int
    backup_dir: str
    dialect: str
    last_backup_at: Optional[str] = None
    last_backup_status: Optional[str] = None
    last_backup_file: Optional[str] = None
    last_backup_error: Optional[str] = None
    backups: List[BackupFileOut]


class BackupConfigIn(BaseModel):
    enabled: bool = True
    frequency: str = Field(default="daily", description="hourly, daily, or weekly")
    time_of_day: str = Field(default="02:00", description="24-hour HH:MM")
    retention_days: int = Field(default=30, ge=1, le=365)
    backup_dir: Optional[str] = None


@router.get("/status", response_model=BackupStatusOut)
def get_backup_status(
    current_user: User = Depends(RequireRoles(["admin"]))
):
    return backup_service.get_backup_status()


@router.put("/config", response_model=BackupStatusOut)
def update_backup_config(
    payload: BackupConfigIn,
    current_user: User = Depends(RequireRoles(["admin"]))
):
    try:
        backup_service.update_backup_schedule(
            enabled=payload.enabled,
            frequency=payload.frequency,
            time_of_day=payload.time_of_day,
            retention_days=payload.retention_days,
            backup_dir=payload.backup_dir,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid backup directory: {exc}")
    return backup_service.get_backup_status()


@router.post("/run")
def run_backup_now(
    current_user: User = Depends(RequireRoles(["admin"]))
):
    try:
        result = backup_service.run_backup()
        return {
            "message": f"Backup created: {result['filename']}",
            **result,
        }
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.get("/download/{filename}")
def download_backup(
    filename: str,
    current_user: User = Depends(RequireRoles(["admin"]))
):
    try:
        file_path = backup_service.get_backup_file_path(filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backup file not found.")

    return FileResponse(
        path=str(file_path),
        filename=file_path.name,
        media_type="application/octet-stream",
    )


@router.delete("/{filename}")
def delete_backup_file(
    filename: str,
    current_user: User = Depends(RequireRoles(["admin"]))
):
    try:
        backup_service.delete_backup(filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backup file not found.")
    return {"message": f"Deleted backup {filename}"}
