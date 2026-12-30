import asyncio
from datetime import date
import os
import sys
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from backend.app.config import settings
from backend.app.database.session import SessionLocal
from backend.app.database.init_db import init_db
from backend.app.api.v1.api_router import api_v1_router
from backend.app.services.backup_service import backup_scheduler_loop
from backend.app.sockets.connection_manager import manager
from backend.app.auth.security import decode_token
from backend.app.services.menu_import.gemini_parser import is_gemini_enabled

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize and seed database on startup
    db = SessionLocal()
    try:
        init_db(db)
    finally:
        db.close()

    stop_event = asyncio.Event()
    backup_task = asyncio.create_task(backup_scheduler_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        try:
            await backup_task
        except Exception:
            pass

app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
    description="Enterprise Backend for ATITHYA - Restaurant Management System",
    lifespan=lifespan
)

# CORS configuration for Desktop & Mobile Wi-Fi clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount REST API
app.include_router(api_v1_router, prefix=settings.API_V1_STR)

@app.middleware("http")
async def enforce_license_expiry(request: Request, call_next):
    path = request.url.path
    api_prefix = settings.API_V1_STR
    exempt_paths = (
        f"{api_prefix}/auth/login",
        f"{api_prefix}/auth/refresh",
        f"{api_prefix}/auth/license-status",
        f"{api_prefix}/auth/vendor/verify-otp",
        f"{api_prefix}/auth/vendor/license/renew",
    )
    if path.startswith(api_prefix) and path not in exempt_paths:
        raw_expiry = (os.environ.get("LICENSE_EXPIRY_DATE") or settings.LICENSE_EXPIRY_DATE or "").strip()
        try:
            expiry_date = date.fromisoformat(raw_expiry)
        except ValueError:
            expiry_date = date(2027, 3, 31)
        if date.today() > expiry_date:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": f"Software license expired on {expiry_date.strftime('%d/%m/%Y')}. Please contact your software provider to renew."
                },
            )
    return await call_next(request)


@app.middleware("http")
async def disable_static_asset_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".html", ".js", ".css")):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response

@app.get("/health", tags=["System"])
def health_check():
    return {
        "status": "online",
        "business_name": settings.BUSINESS_NAME,
        "mode": "Local On-Premises Server",
        "api_version": "v1",
        "gemini_enabled": is_gemini_enabled(),
    }

# Real-Time WebSocket endpoint
@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    token: str = Query(None)
):
    user_info = None
    if token:
        payload = decode_token(token)
        if payload:
            user_info = {"user_id": payload.get("sub"), "role": payload.get("role")}

    await manager.connect(websocket, user_info=user_info)
    try:
        while True:
            # Keep socket alive and receive client heartbeats/events
            data = await websocket.receive_text()
            # Echo or process client ping
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)

def _resolve_frontend_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        frozen_dir = Path(sys._MEIPASS) / "desktop" / "frontend"
        if frozen_dir.exists():
            return frozen_dir
    return Path(__file__).resolve().parent.parent.parent / "desktop" / "frontend"


# Mount desktop frontend statically for same-origin browser and desktop terminal access
FRONTEND_DIR = _resolve_frontend_dir()
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
