from __future__ import annotations

import asyncio
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import AppSettings, load_settings, save_settings
from .database import (
    add_trip,
    get_trip_stats,
    init_db,
    list_charges,
    list_command_log,
    list_trips,
    log_command,
)
from .elpriser import compute_smart_charge_plan, get_electricity_prices
from .vehicle_client import controller

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="ë-C4 Companion", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _on_startup() -> None:
    init_db()


# --- Pydantic payloads ---

class TogglePayload(BaseModel):
    active: bool


class ChargeControlPayload(BaseModel):
    percentage: int = Field(ge=50, le=100)
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)


class SmartPlanPayload(BaseModel):
    target_soc: int = Field(default=80, ge=50, le=100)
    departure_time: str = Field(default="07:00")


class TripCreatePayload(BaseModel):
    started_at: str
    ended_at: str
    from_label: str
    to_label: str
    distance_km: float = Field(gt=0)
    energy_kwh: float = Field(gt=0)
    avg_speed_kmh: float = Field(default=65.0, gt=0)
    start_soc: int = Field(ge=0, le=100)
    end_soc: int = Field(ge=0, le=100)
    ambient_temp_c: float = 7.0
    category: str = "Privat"


# --- API endpoints ---

@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "app": "ec4-companion"}


@app.get("/api/status")
async def get_status(from_cache: bool = True) -> dict[str, Any]:
    settings = load_settings()
    return await controller.get_status(settings, from_cache=from_cache)


@app.post("/api/wakeup")
async def wakeup() -> dict[str, Any]:
    settings = load_settings()
    res = await controller.wakeup(settings)
    log_command("Wake-up", res["message"], "ok" if res["ok"] else "rate_limited")
    return res


@app.post("/api/charge/now")
async def charge_now(payload: TogglePayload) -> dict[str, Any]:
    settings = load_settings()
    try:
        res = await controller.set_charge_now(settings, payload.active)
        log_command("Opladning", res["message"], "ok")
        return res
    except Exception as exc:
        log_command("Opladning", str(exc), "error")
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/charge/control")
async def charge_control(payload: ChargeControlPayload) -> dict[str, Any]:
    settings = load_settings()
    try:
        res = await controller.set_charge_control(
            settings,
            percentage=payload.percentage,
            hour=payload.hour,
            minute=payload.minute,
        )
        log_command("Ladeplan", res["message"], "ok")
        return res
    except Exception as exc:
        log_command("Ladeplan", str(exc), "error")
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/preconditioning")
async def preconditioning(payload: TogglePayload) -> dict[str, Any]:
    settings = load_settings()
    try:
        res = await controller.set_preconditioning(settings, payload.active)
        log_command("Klima / Forvarmning", res["message"], "ok")
        return res
    except Exception as exc:
        log_command("Klima / Forvarmning", str(exc), "error")
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/doors/lock")
async def lock_doors(payload: TogglePayload) -> dict[str, Any]:
    settings = load_settings()
    try:
        res = await controller.set_lock(settings, payload.active)
        log_command("Dørlås", res["message"], "ok")
        return res
    except Exception as exc:
        log_command("Dørlås", str(exc), "error")
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/horn")
async def horn() -> dict[str, Any]:
    settings = load_settings()
    try:
        res = await controller.trigger_horn(settings, count=2)
        log_command("Horn", res["message"], "ok")
        return res
    except Exception as exc:
        log_command("Horn", str(exc), "error")
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/lights")
async def lights() -> dict[str, Any]:
    settings = load_settings()
    try:
        res = await controller.trigger_lights(settings, duration=10)
        log_command("Blinklys", res["message"], "ok")
        return res
    except Exception as exc:
        log_command("Blinklys", str(exc), "error")
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/elpriser")
async def elpriser() -> dict[str, Any]:
    settings = load_settings()
    return await get_electricity_prices(settings)


@app.post("/api/elpriser/plan")
async def smart_charge_plan(payload: SmartPlanPayload) -> dict[str, Any]:
    settings = load_settings()
    status = await controller.get_status(settings, from_cache=True)
    current_soc = int(status.get("soc") or 50)
    return await compute_smart_charge_plan(
        settings=settings,
        current_soc=current_soc,
        target_soc=payload.target_soc,
        departure_time=payload.departure_time,
    )


@app.get("/api/trips")
async def trips() -> dict[str, Any]:
    return {
        "stats": get_trip_stats(),
        "trips": list_trips(),
        "charges": list_charges(),
    }


@app.post("/api/trips")
async def create_trip(payload: TripCreatePayload) -> dict[str, Any]:
    item = add_trip(payload.model_dump())
    return {"ok": True, "trip": item}


@app.get("/api/log")
async def command_log() -> dict[str, Any]:
    return {"entries": list_command_log()}


@app.get("/api/settings")
async def get_settings() -> AppSettings:
    return load_settings()


@app.put("/api/settings")
async def update_settings(new_settings: AppSettings) -> AppSettings:
    saved = save_settings(new_settings)
    log_command("Indstillinger", f"Tilstand: {saved.mode}, Prisområde: {saved.price_area}", "ok")
    return saved


@app.get("/api/psacc/vehicles")
async def discover_psacc_vehicles() -> dict[str, Any]:
    settings = load_settings()
    try:
        return await controller.discover_vehicles(settings)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Kunne ikke hente biler fra PSA Car Controller: {exc}")


@app.api_route("/psacc-login/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_psacc_login(path: str, request: Request) -> Response:
    settings = load_settings()
    base = settings.psacc_url.rstrip("/")
    query = f"?{request.url.query}" if request.url.query else ""
    target = f"{base}/{path}{query}"
    body = await request.body()

    def _forward() -> tuple[int, bytes, str]:
        headers = {}
        if "content-type" in request.headers:
            headers["Content-Type"] = request.headers["content-type"]
        req = urllib.request.Request(
            target,
            data=body if request.method in ("POST", "PUT") else None,
            headers=headers,
            method=request.method,
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "text/html")
        except urllib.error.HTTPError as err:
            return err.code, err.read(), err.headers.get("Content-Type", "text/html")

    try:
        status_code, content, content_type = await asyncio.to_thread(_forward)
        return Response(content=content, status_code=status_code, media_type=content_type.split(";")[0])
    except Exception as exc:
        html = (
            "<html><body style='font-family:sans-serif;padding:32px;max-width:540px;margin:auto;'>"
            "<h2>MyCitroën-forbindelsen er ikke startet endnu</h2>"
            f"<p>Kunne ikke kontakte den indbyggede PSA Car Controller ({exc}).</p>"
            "<p>Når appen er udrullet via Render/Docker, kører MyCitroën-login automatisk her.</p>"
            "</body></html>"
        )
        return Response(content=html, status_code=503, media_type="text/html")


# --- Static PWA files ---
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
