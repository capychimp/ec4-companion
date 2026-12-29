from __future__ import annotations

import asyncio
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import AppSettings, ClimateSchedule, load_settings, save_settings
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
DK_TZ = ZoneInfo("Europe/Copenhagen")
_LAST_FIRED_SCHEDULES: dict[str, str] = {}

app = FastAPI(title="ë-C4 Companion", version="1.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


async def _climate_scheduler_loop() -> None:
    """Tjekker hvert 30. sekund om en programmeret forvarmning skal starte (dansk tid)."""
    while True:
        try:
            now_dk = datetime.now(DK_TZ)
            today_key = now_dk.strftime("%Y-%m-%d")
            now_hhmm = now_dk.strftime("%H:%M")
            weekday = now_dk.weekday()  # 0=Man .. 6=Søn
            settings = load_settings()
            for sched in settings.climate_schedules:
                if not sched.enabled:
                    continue
                if weekday in sched.days and sched.time == now_hhmm:
                    if _LAST_FIRED_SCHEDULES.get(sched.id) != today_key:
                        _LAST_FIRED_SCHEDULES[sched.id] = today_key
                        res = await controller.set_preconditioning(settings, True)
                        log_command(
                            f"Planlagt varme ({sched.label})",
                            res.get("message", "Startet"),
                            "ok" if res.get("ok") else "error",
                        )
        except Exception:
            pass
        await asyncio.sleep(30)


@app.on_event("startup")
async def _on_startup() -> None:
    init_db()
    asyncio.create_task(_climate_scheduler_loop())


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


@app.get("/api/debug/raw")
async def debug_raw() -> Any:
    settings = load_settings()
    if settings.mode != "psacc":
        return {"mode": "demo"}
    base = settings.psacc_url.rstrip("/")
    url = f"{base}/get_vehicleinfo/{settings.vin}?from_cache=0"
    return await asyncio.to_thread(controller._http_get_json_sync, url, 15)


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


@app.get("/api/climate/schedules")
async def get_climate_schedules() -> dict[str, Any]:
    settings = load_settings()
    return {"schedules": [s.model_dump() for s in settings.climate_schedules]}


@app.put("/api/climate/schedules")
async def update_climate_schedules(payload: list[ClimateSchedule]) -> dict[str, Any]:
    settings = load_settings()
    settings.climate_schedules = payload
    save_settings(settings)
    active_cnt = sum(1 for s in payload if s.enabled)
    log_command("Varmeplan", f"Gemte {len(payload)} tidsplaner ({active_cnt} aktive)", "ok")
    return {"ok": True, "schedules": [s.model_dump() for s in settings.climate_schedules]}


@app.get("/api/trips")
async def trips() -> dict[str, Any]:
    settings = load_settings()
    if settings.mode == "psacc":
        try:
            return await controller.get_psacc_trips_and_charges(settings)
        except Exception as exc:
            return {
                "source": "psacc",
                "error": str(exc),
                "stats": {
                    "trip_count": 0,
                    "total_km": 0.0,
                    "total_kwh": 0.0,
                    "avg_consumption_kwh_100km": 0.0,
                    "charged_kwh": 0.0,
                    "total_charge_cost_dkk": 0.0,
                    "avg_kwh_price_dkk": 0.0,
                    "estimated_cost_per_km_dkk": 0.0,
                },
                "trips": [],
                "charges": [],
            }
    return {
        "source": "demo",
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_PROXY_OPENER = urllib.request.build_opener(_NoRedirect)


async def _proxy_to_psacc(target_path: str, request: Request) -> Response:
    settings = load_settings()
    base = settings.psacc_url.rstrip("/")
    query = f"?{request.url.query}" if request.url.query else ""
    target = f"{base}/{target_path.lstrip('/')}{query}"
    body = await request.body()

    def _forward() -> tuple[int, bytes, str, list[tuple[str, str]]]:
        headers = {}
        for h_name in ("content-type", "cookie", "accept", "x-requested-with"):
            if h_name in request.headers:
                headers[h_name] = request.headers[h_name]
        req = urllib.request.Request(
            target,
            data=body if request.method in ("POST", "PUT", "PATCH") else None,
            headers=headers,
            method=request.method,
        )
        try:
            with _PROXY_OPENER.open(req, timeout=180) as resp:
                resp_headers = list(resp.headers.items())
                return resp.status, resp.read(), resp.headers.get("Content-Type", "text/html"), resp_headers
        except urllib.error.HTTPError as err:
            resp_headers = list(err.headers.items()) if err.headers else []
            return err.code, err.read(), err.headers.get("Content-Type", "text/html") if err.headers else "text/html", resp_headers

    try:
        status_code, content, content_type, resp_headers = await asyncio.to_thread(_forward)
        out = Response(content=content, status_code=status_code, media_type=content_type.split(";")[0])
        for k, v in resp_headers:
            kl = k.lower()
            if kl == "location":
                out.headers["Location"] = v
            elif kl == "set-cookie":
                out.headers.append("Set-Cookie", v)
        return out
    except Exception as exc:
        log_tail = ""
        log_file = Path("/app/data/psacc/psacc.log")
        if log_file.exists():
            try:
                log_tail = "\n".join(log_file.read_text(encoding="utf-8", errors="ignore").splitlines()[-25:])
            except Exception:
                pass
        html = (
            "<html><head><meta charset='utf-8'><meta http-equiv='refresh' content='4'></head>"
            "<body style='font-family:sans-serif;padding:32px;max-width:620px;margin:auto;color:#0f172a;'>"
            "<h2>Starter MyCitroën-login...</h2>"
            "<p>PSA Car Controller starter op i baggrunden (siden genindlæser automatisk om 4 sekunder).</p>"
            f"<p style='color:#64748b;font-size:13px;'>Detalje: {exc}</p>"
            + (f"<pre style='background:#0f172a;color:#e2e8f0;padding:12px;border-radius:10px;overflow:auto;font-size:12px;'>{log_tail}</pre>" if log_tail else "")
            + "</body></html>"
        )
        return Response(content=html, status_code=503, media_type="text/html")


@app.api_route("/psacc-login", methods=["GET", "POST"])
@app.api_route("/psacc-login/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_psacc_login(request: Request, path: str = "") -> Response:
    if not path:
        return Response(status_code=302, headers={"Location": "/config"})
    return await _proxy_to_psacc(path, request)


@app.api_route("/_dash-{path:path}", methods=["GET", "POST"])
async def proxy_psacc_dash(path: str, request: Request) -> Response:
    return await _proxy_to_psacc(f"_dash-{path}", request)


@app.api_route("/assets/{path:path}", methods=["GET"])
async def proxy_psacc_assets(path: str, request: Request) -> Response:
    return await _proxy_to_psacc(f"assets/{path}", request)


@app.api_route("/config{path:path}", methods=["GET", "POST"])
async def proxy_psacc_config(path: str, request: Request) -> Response:
    return await _proxy_to_psacc(f"config{path}", request)


@app.api_route("/otp{path:path}", methods=["GET", "POST"])
async def proxy_psacc_otp(path: str, request: Request) -> Response:
    return await _proxy_to_psacc(f"otp{path}", request)


# --- AFIR Live Charger Availability (Vejdirektoratet Dataudveksleren + Eco-Movement) ---
@app.get("/api/chargers/afir-status")
async def afir_status() -> dict[str, Any]:
    from .afir_chargers import afir_hub
    return afir_hub.status_summary()


@app.get("/api/chargers/availability")
async def charger_availability(
    lat: float,
    lon: float,
    radius_km: float = 1.5,
    min_kw: int = 0,
    operator: str = "",
) -> dict[str, Any]:
    from .afir_chargers import afir_hub
    return afir_hub.query_availability(lat=lat, lon=lon, radius_km=radius_km, min_kw=min_kw, operator=operator)


# --- Static PWA files ---
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


@app.head("/")
async def index_head() -> Response:
    return Response(status_code=200)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
