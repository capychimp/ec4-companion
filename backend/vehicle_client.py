from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .config import AppSettings


class VehicleController:
    """Fælles controller med både Demo-tilstand og live Stellantis/PSA Car Controller-bro."""

    def __init__(self) -> None:
        self._last_wakeup_ts: float = 0.0
        self._demo_state: dict[str, Any] = {
            "soc": 68,
            "range_km": 224,
            "charging_status": "Stopped",  # InProgress | Stopped | Disconnected | Finished
            "plugged": True,
            "charging_rate_kmh": 0,
            "charging_power_kw": 0.0,
            "remaining_time_min": 0,
            "charge_limit_pct": 80,
            "delayed_charge_hour": 2,
            "delayed_charge_minute": 0,
            "preconditioning_active": False,
            "target_temp_c": 21,
            "cabin_temp_c": 9.5,
            "locked": True,
            "odometer_km": 38412,
            "battery_12v_pct": 88,
            "location": {
                "lat": 55.6415,
                "lon": 12.0803,
                "label": "Roskilde, Danmark",
            },
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "last_action": "Klar",
        }

    def _wakeup_remaining_cooldown(self, settings: AppSettings) -> int:
        elapsed = time.time() - self._last_wakeup_ts
        remaining = int(settings.wakeup_cooldown_sec - elapsed)
        return max(0, remaining)

    def _http_get_json_sync(self, url: str) -> Any:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "ec4-companion-app/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"raw": raw}

    @staticmethod
    def _safe_int(val: Any, default: int = 0) -> int:
        if val is None or val == "":
            return default
        try:
            return int(round(float(val)))
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _parse_iso_duration_min(val: Any) -> int:
        """Konverterer Stellantis ISO-8601 varighed (f.eks. 'PT2H25M', 'PT45M', 'PT0S') til minutter."""
        if val is None or val == "":
            return 0
        if isinstance(val, (int, float)):
            return int(round(val))
        s = str(val).strip().upper()
        if s.isdigit():
            return int(s)
        m = re.match(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", s)
        if not m:
            return 0
        days, hours, mins, secs = (int(x) if x else 0 for x in m.groups())
        return days * 1440 + hours * 60 + mins + (1 if secs >= 30 else 0)

    def _parse_psacc_status(self, raw: dict[str, Any], settings: AppSettings) -> dict[str, Any]:
        """Normaliserer PSA Car Controller / Stellantis Connected Car v4 JSON til appens format."""
        energies = raw.get("energy") or []
        electric = next(
            (e for e in energies if str(e.get("type", "")).lower() == "electric"),
            energies[0] if energies else {},
        )
        charging = electric.get("charging") or {}
        precond = (raw.get("preconditionning") or {}).get("air_conditioning") or {}
        doors = raw.get("doors_state") or {}
        odometer = raw.get("odometer") or {}
        last_pos = raw.get("last_position") or {}
        coords = (last_pos.get("geometry") or {}).get("coordinates") or []

        soc = self._safe_int(electric.get("level"), 0)
        autonomy = self._safe_int(electric.get("autonomy"), 0)
        charging_status = str(charging.get("status") or "Disconnected")
        plugged = bool(charging.get("plugged", charging_status != "Disconnected"))
        rate_kmh = self._safe_int(charging.get("charging_rate"), 0)
        est_kw = round(rate_kmh / 6.0, 1) if charging_status.lower() == "inprogress" else 0.0

        locked_states = doors.get("locked_states") or []
        is_locked = "Locked" in locked_states or (len(locked_states) > 0 and "Unlocked" not in locked_states)

        lat = lon = None
        if len(coords) >= 2:
            try:
                lat = float(coords[1])
                lon = float(coords[0])
            except (ValueError, TypeError):
                lat = lon = None

        return {
            "mode": "psacc",
            "connected": True,
            "car_name": settings.car_name,
            "vin": settings.vin,
            "soc": soc,
            "range_km": autonomy,
            "charging_status": charging_status,
            "plugged": plugged,
            "charging_rate_kmh": rate_kmh,
            "charging_power_kw": est_kw,
            "remaining_time_min": self._parse_iso_duration_min(charging.get("remaining_time")),
            "charge_limit_pct": settings.target_soc_default,
            "delayed_charge_hour": 0,
            "delayed_charge_minute": 0,
            "preconditioning_active": str(precond.get("status", "")).lower() == "enabled",
            "target_temp_c": 21,
            "cabin_temp_c": None,
            "locked": is_locked,
            "odometer_km": self._safe_int(odometer.get("mileage"), 0),
            "battery_12v_pct": (raw.get("battery") or {}).get("voltage"),
            "location": {
                "lat": lat,
                "lon": lon,
                "label": f"{lat:.4f}, {lon:.4f}" if lat is not None and lon is not None else "Ukendt position",
            },
            "updated_at": electric.get("updated_at") or datetime.now().isoformat(timespec="seconds"),
            "wakeup_cooldown_remaining_sec": self._wakeup_remaining_cooldown(settings),
        }

    def _build_demo_status(self, settings: AppSettings) -> dict[str, Any]:
        s = self._demo_state
        # Hvis ladning er i gang i demo, simulerer vi langsom stigning i SoC
        if s["charging_status"] == "InProgress" and s["soc"] < s["charge_limit_pct"]:
            s["charging_power_kw"] = settings.charger_power_kw
            s["charging_rate_kmh"] = int(settings.charger_power_kw * 6.2)
            kwh_left = ((s["charge_limit_pct"] - s["soc"]) / 100.0) * settings.battery_capacity_kwh
            s["remaining_time_min"] = max(1, int((kwh_left / max(settings.charger_power_kw, 1.4)) * 60))
        else:
            s["charging_power_kw"] = 0.0
            s["charging_rate_kmh"] = 0
            s["remaining_time_min"] = 0

        s["range_km"] = int(round((s["soc"] / 100.0) * 330))
        return {
            "mode": "demo",
            "connected": True,
            "car_name": settings.car_name,
            "vin": settings.vin,
            **s,
            "wakeup_cooldown_remaining_sec": self._wakeup_remaining_cooldown(settings),
        }

    async def get_status(self, settings: AppSettings, from_cache: bool = True) -> dict[str, Any]:
        if settings.mode != "psacc":
            return self._build_demo_status(settings)

        base = settings.psacc_url.rstrip("/")
        cache_q = "?from_cache=1" if from_cache else ""
        url = f"{base}/get_vehicleinfo/{urllib.parse.quote(settings.vin)}{cache_q}"
        try:
            raw = await asyncio.to_thread(self._http_get_json_sync, url)
            return self._parse_psacc_status(raw, settings)
        except Exception as exc:
            return {
                "mode": "psacc",
                "connected": False,
                "error": f"Kunne ikke kontakte PSA Car Controller på {base}: {exc}",
                "car_name": settings.car_name,
                "vin": settings.vin,
                "soc": 0,
                "range_km": 0,
                "charging_status": "Disconnected",
                "plugged": False,
                "charging_rate_kmh": 0,
                "charging_power_kw": 0.0,
                "remaining_time_min": 0,
                "charge_limit_pct": settings.target_soc_default,
                "preconditioning_active": False,
                "target_temp_c": 21,
                "locked": True,
                "odometer_km": 0,
                "location": {"lat": None, "lon": None, "label": "Ingen forbindelse"},
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "wakeup_cooldown_remaining_sec": self._wakeup_remaining_cooldown(settings),
            }

    async def discover_vehicles(self, settings: AppSettings) -> dict[str, Any]:
        if settings.mode != "psacc":
            return {"vehicles": [{"vin": settings.vin, "label": "Citroën ë-C4 (Demo)"}]}
        base = settings.psacc_url.rstrip("/")
        raw = await asyncio.to_thread(self._http_get_json_sync, f"{base}/vehicles")
        return {"vehicles": raw}

    async def wakeup(self, settings: AppSettings) -> dict[str, Any]:
        rem = self._wakeup_remaining_cooldown(settings)
        if rem > 0:
            return {
                "ok": False,
                "rate_limited": True,
                "cooldown_remaining_sec": rem,
                "message": f"Venter {rem} sek. før næste wake-up for at beskytte mod Stellantis API-begrænsning.",
            }
        self._last_wakeup_ts = time.time()
        if settings.mode != "psacc":
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": "Bilen er vækket og status er opdateret (Demo)."}

        base = settings.psacc_url.rstrip("/")
        url = f"{base}/wakeup/{urllib.parse.quote(settings.vin)}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": "Wake-up sendt til bilen via PSA Car Controller."}

    async def set_charge_now(self, settings: AppSettings, start: bool) -> dict[str, Any]:
        if settings.mode != "psacc":
            if start:
                self._demo_state["plugged"] = True
                self._demo_state["charging_status"] = "InProgress"
                if self._demo_state["soc"] >= self._demo_state["charge_limit_pct"]:
                    self._demo_state["charge_limit_pct"] = 100
                msg = "Opladning startet (11 kW AC)."
            else:
                self._demo_state["charging_status"] = "Stopped"
                msg = "Opladning sat på pause."
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": msg}

        base = settings.psacc_url.rstrip("/")
        flag = 1 if start else 0
        url = f"{base}/charge_now/{urllib.parse.quote(settings.vin)}/{flag}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": "Opladning startet." if start else "Opladning stoppet."}

    async def set_charge_control(
        self,
        settings: AppSettings,
        percentage: int,
        hour: int | None = None,
        minute: int | None = None,
    ) -> dict[str, Any]:
        percentage = max(50, min(100, percentage))
        if settings.mode != "psacc":
            self._demo_state["charge_limit_pct"] = percentage
            if hour is not None and minute is not None:
                self._demo_state["delayed_charge_hour"] = hour
                self._demo_state["delayed_charge_minute"] = minute
                msg = f"Ladeplan sat: stop ved {percentage}%, start kl. {hour:02d}:{minute:02d}."
            else:
                msg = f"Ladegrænse sat til {percentage}%."
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": msg}

        base = settings.psacc_url.rstrip("/")
        params = {"vin": settings.vin, "percentage": percentage}
        if hour is not None and minute is not None:
            params["hour"] = hour
            params["minute"] = minute
        url = f"{base}/charge_control?{urllib.parse.urlencode(params)}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": f"Ladegrænse ({percentage}%) sendt til bilen."}

    async def set_preconditioning(self, settings: AppSettings, activate: bool) -> dict[str, Any]:
        if settings.mode != "psacc":
            self._demo_state["preconditioning_active"] = activate
            self._demo_state["cabin_temp_c"] = 21.0 if activate else 9.5
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            msg = "Forvarmning startet (kabinen varmes op til 21°C)." if activate else "Forvarmning stoppet."
            return {"ok": True, "message": msg}

        base = settings.psacc_url.rstrip("/")
        flag = 1 if activate else 0
        url = f"{base}/preconditioning/{urllib.parse.quote(settings.vin)}/{flag}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": "Forvarmning aktiveret." if activate else "Forvarmning stoppet."}

    async def set_lock(self, settings: AppSettings, lock: bool) -> dict[str, Any]:
        if settings.mode != "psacc":
            self._demo_state["locked"] = lock
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": "Døre er låst." if lock else "Døre er låst op."}

        base = settings.psacc_url.rstrip("/")
        flag = 1 if lock else 0
        url = f"{base}/lock_door/{urllib.parse.quote(settings.vin)}/{flag}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": "Låsekommando sendt." if lock else "Oplåsningskommando sendt."}

    async def trigger_horn(self, settings: AppSettings, count: int = 2) -> dict[str, Any]:
        if settings.mode != "psacc":
            return {"ok": True, "message": f"Horn aktiveret ({count} korte dyt) i Demo-tilstand."}
        base = settings.psacc_url.rstrip("/")
        url = f"{base}/horn/{urllib.parse.quote(settings.vin)}/{count}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": "Horn-kommando sendt til bilen."}

    async def trigger_lights(self, settings: AppSettings, duration: int = 10) -> dict[str, Any]:
        if settings.mode != "psacc":
            return {"ok": True, "message": f"Blinklys aktiveret i {duration} sek. i Demo-tilstand."}
        base = settings.psacc_url.rstrip("/")
        url = f"{base}/lights/{urllib.parse.quote(settings.vin)}/{duration}"
        await asyncio.to_thread(self._http_get_json_sync, url)
        return {"ok": True, "message": "Blinklys-kommando sendt til bilen."}


controller = VehicleController()
