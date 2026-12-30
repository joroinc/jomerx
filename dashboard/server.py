"""Local-only FastAPI server for the JOMERX Command Cockpit (binds strictly to 127.0.0.1:8090)."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import threading
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from .collector import collect_all_metrics
from .db import (
    add_revenue_entry,
    delete_revenue_entry,
    get_history,
    get_latest_snapshot,
    get_revenue_summary,
    get_settings,
    init_db,
    save_snapshot,
    update_settings,
)

DASHBOARD_DIR = Path(__file__).resolve().parent
REPO_ROOT = DASHBOARD_DIR.parent

app = FastAPI(title="JOMERX Command Cockpit (Local)", docs_url=None, redoc_url=None)


class SettingsPayload(BaseModel):
    partner_org: str | None = None
    telemetry_key: str | None = None
    monthly_goal_usd: str | None = None
    milestone1_goal_usd: str | None = None
    target_date: str | None = None
    app01_url: str | None = None
    app02_url: str | None = None
    app03_url: str | None = None


class RevenuePayload(BaseModel):
    month_key: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    app_code: str = Field(..., min_length=2, max_length=20)
    plan_name: str = Field(..., min_length=2, max_length=40)
    amount_usd: float = Field(..., ge=0.0)
    shops_count: int = Field(default=1, ge=0)
    note: str = ""


AUTO_REFRESH_SECONDS = 120
_sync_lock: asyncio.Lock | None = None
_bg_task: asyncio.Task[Any] | None = None


def _port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


async def _sync_metrics(force_insert: bool = False) -> dict[str, Any]:
    global _sync_lock
    if _sync_lock is None:
        _sync_lock = asyncio.Lock()
    async with _sync_lock:
        settings = get_settings()
        data = await collect_all_metrics(settings)
        save_snapshot(data, force_insert=force_insert)
        return {
            "settings": _mask_settings(settings),
            "latest": get_latest_snapshot(),
            "history": get_history(limit=60),
            "revenue": get_revenue_summary(),
        }


async def _auto_poll_loop() -> None:
    while True:
        try:
            await _sync_metrics(force_insert=False)
        except Exception:
            pass
        await asyncio.sleep(AUTO_REFRESH_SECONDS)


@app.on_event("startup")
async def _startup() -> None:
    global _bg_task
    init_db()
    _bg_task = asyncio.create_task(_auto_poll_loop())


@app.on_event("shutdown")
async def _shutdown() -> None:
    if _bg_task is not None:
        _bg_task.cancel()


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    html_path = DASHBOARD_DIR / "static" / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/favicon.ico")
async def favicon() -> FileResponse:
    fav_path = DASHBOARD_DIR / "static" / "favicon.png"
    if not fav_path.exists():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(fav_path, media_type="image/png")


@app.post("/api/start-local-app01")
async def api_start_local_app01() -> dict[str, Any]:
    """Start local App #1 (Jomerx PO) sandbox on 127.0.0.1:8091 if not already running."""
    if _port_open(8091):
        return {"status": "already_running", "url": "http://127.0.0.1:8091"}

    pyw = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw if pyw.exists() else sys.executable)
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

    subprocess.Popen(
        [
            exe,
            "-m",
            "uvicorn",
            "apps.po_to_draft_order.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8091",
        ],
        cwd=str(REPO_ROOT),
        creationflags=creationflags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(20):
        await asyncio.sleep(0.25)
        if _port_open(8091):
            return {"status": "started", "url": "http://127.0.0.1:8091"}
    return {"status": "starting", "url": "http://127.0.0.1:8091"}


@app.post("/api/shutdown")
async def api_shutdown() -> dict[str, str]:
    """Cleanly stop the local background Cockpit server from the browser."""

    def _stop() -> None:
        import time

        time.sleep(0.3)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=_stop, daemon=True).start()
    return {"status": "shutting_down"}


def _mask_settings(raw: dict[str, str]) -> dict[str, Any]:
    key = raw.get("telemetry_key") or ""
    target_str = raw.get("target_date") or "2027-05-27"
    try:
        target_dt = date.fromisoformat(target_str)
        days_left = max(0, (target_dt - date.today()).days)
    except ValueError:
        days_left = 0

    return {
        "studio_name": raw.get("studio_name") or "JOMERX",
        "partner_org": raw.get("partner_org") or "jomerx",
        "has_telemetry_key": bool(key),
        "telemetry_key_masked": (
            f"{key[:6]}...{key[-4:]}" if len(key) > 12 else ("***" if key else "")
        ),
        "monthly_goal_usd": float(raw.get("monthly_goal_usd") or 3000),
        "milestone1_goal_usd": float(raw.get("milestone1_goal_usd") or 300),
        "target_date": target_str,
        "days_to_target": days_left,
        "app01_url": raw.get("app01_url") or "http://127.0.0.1:8091",
        "app02_url": raw.get("app02_url") or "",
        "app03_url": raw.get("app03_url") or "",
    }


@app.get("/api/state")
async def api_state() -> dict[str, Any]:
    settings = get_settings()
    latest = get_latest_snapshot()
    if latest is None:
        latest = await collect_all_metrics(settings)
        save_snapshot(latest)
        latest = get_latest_snapshot()
    return {
        "settings": _mask_settings(settings),
        "latest": latest,
        "history": get_history(limit=60),
        "revenue": get_revenue_summary(),
    }


@app.post("/api/refresh")
async def api_refresh(auto: bool = False) -> dict[str, Any]:
    return await _sync_metrics(force_insert=not auto)


@app.post("/api/settings")
async def api_update_settings(payload: SettingsPayload) -> dict[str, Any]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    updated = update_settings(updates)
    return {"settings": _mask_settings(updated)}


@app.post("/api/revenue")
async def api_add_revenue(payload: RevenuePayload) -> dict[str, Any]:
    entry_id = add_revenue_entry(
        month_key=payload.month_key,
        app_code=payload.app_code,
        plan_name=payload.plan_name,
        amount_usd=payload.amount_usd,
        shops_count=payload.shops_count,
        note=payload.note,
    )
    return {"id": entry_id, "revenue": get_revenue_summary()}


@app.delete("/api/revenue/{entry_id}")
async def api_delete_revenue(entry_id: int) -> dict[str, Any]:
    delete_revenue_entry(entry_id)
    return {"revenue": get_revenue_summary()}
