from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .config import AppSettings, save_settings


class VehicleController:
    """Fælles controller med både Demo-tilstand og live Stellantis/PSA Car Controller-bro."""

    def __init__(self) -> None:
        self._last_wakeup_ts: float = 0.0
        self._demo_state: dict[str, Any] = {
            "soc": 68,
            "range_km": 224,
            "charging_status": "Stopped",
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

    def _http_get_json_sync(self, url: str, timeout: int = 15) -> Any:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "ec4-companion-app/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
    def _safe_float(val: Any, default: float = 0.0) -> float:
        if val is None or val == "":
            return default
        try:
            return float(val)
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

    @staticmethod
    def _check_psacc_result(res: Any, action_label: str, hint: str = "") -> tuple[bool, str]:
        if isinstance(res, dict) and res.get("error"):
            return False, f"{action_label} fejlede: {res['error']}"
        if res is False:
            extra = f" ({hint})" if hint else ""
            return False, f"Bilen udførte ikke {action_label.lower()}{extra}."
        return True, ""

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
        odometer = raw.get("timed_odometer") or raw.get("odometer") or {}
        last_pos = raw.get("last_position") or {}
        coords = (last_pos.get("geometry") or {}).get("coordinates") or []

        soc = self._safe_int(electric.get("level"), 0)
        autonomy = self._safe_int(electric.get("autonomy"), 0)
        charging_status = str(charging.get("status") or "Disconnected")
        charging_mode = str(charging.get("charging_mode") or "")
        plugged = bool(charging.get("plugged", charging_status.lower() not in ("disconnected", "no")))
        is_actively_charging = (
            charging_status.lower() == "inprogress"
            and plugged
            and charging_mode.lower() != "no"
        )
        rate_kmh = self._safe_int(charging.get("charging_rate"), 0) if is_actively_charging else 0
        est_kw = round(rate_kmh / 6.0, 1) if is_actively_charging and rate_kmh > 0 else 0.0
        rem_min = self._parse_iso_duration_min(charging.get("remaining_time")) if is_actively_charging else 0

        # Læs bilens egne gemte varmeplaner fra Stellantis (preconditionning.air_conditioning.programs)
        car_programs = []
        raw_programs = precond.get("programs") or []
        if isinstance(raw_programs, list):
            for idx, prog in enumerate(raw_programs):
                if not isinstance(prog, dict):
                    continue
                slot = prog.get("slot") or prog.get("start") or ""
                occ = prog.get("occurence") or prog.get("occurrence") or {}
                days = occ.get("day") if isinstance(occ, dict) else []
                car_programs.append(
                    {
                        "id": idx + 1,
                        "enabled": bool(prog.get("enabled", False)),
                        "start": str(slot),
                        "days": days if isinstance(days, list) else [],
                    }
                )

        locked_states = doors.get("locked_states") or []
        is_locked = "Locked" in locked_states or (len(locked_states) > 0 and "Unlocked" not in locked_states)

        lat = lon = None
        if len(coords) >= 2:
            try:
                lat = float(coords[1])
                lon = float(coords[0])
            except (ValueError, TypeError):
                lat = lon = None

        odo_km = self._safe_int(odometer.get("mileage"), 0)
        if odo_km == 0:
            pos_props = last_pos.get("properties") or {}
            odo_km = self._safe_int(pos_props.get("odometer"), 0)

        # Brug det nyeste tidsstempel fra bilen
        timestamps = [
            ts
            for ts in (
                raw.get("updated_at"),
                electric.get("updated_at"),
                odometer.get("created_at"),
                last_pos.get("properties", {}).get("updated_at") if isinstance(last_pos.get("properties"), dict) else None,
            )
            if ts
        ]
        newest_ts = max(timestamps) if timestamps else datetime.now().isoformat(timespec="seconds")

        return {
            "mode": "psacc",
            "connected": True,
            "car_name": settings.car_name,
            "vin": settings.vin,
            "soc": soc,
            "range_km": autonomy,
            "charging_status": "InProgress" if is_actively_charging else charging_status,
            "charging_mode": charging_mode,
            "plugged": plugged,
            "charging_rate_kmh": rate_kmh,
            "charging_power_kw": est_kw,
            "remaining_time_min": rem_min,
            "charge_limit_pct": settings.target_soc_default,
            "delayed_charge_hour": settings.delayed_charge_hour,
            "delayed_charge_minute": settings.delayed_charge_minute,
            "preconditioning_active": str(precond.get("status", "")).lower() == "enabled",
            "car_climate_programs": car_programs,
            "target_temp_c": 21,
            "cabin_temp_c": None,
            "locked": is_locked,
            "odometer_km": odo_km,
            "battery_12v_pct": (raw.get("battery") or {}).get("voltage"),
            "location": {
                "lat": lat,
                "lon": lon,
                "label": f"{lat:.4f}, {lon:.4f}" if lat is not None and lon is not None else "Ukendt position",
            },
            "updated_at": newest_ts,
            "wakeup_cooldown_remaining_sec": self._wakeup_remaining_cooldown(settings),
        }

    def _build_demo_status(self, settings: AppSettings) -> dict[str, Any]:
        s = self._demo_state
        s["charge_limit_pct"] = settings.target_soc_default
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
                "error": f"Kunne ikke hente bilstatus fra PSA Car Controller ({base}): {exc}",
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
        raw = await asyncio.to_thread(self._http_get_json_sync, f"{base}/get_vehicles")
        return {"vehicles": raw}

    async def get_psacc_trips_and_charges(self, settings: AppSettings) -> dict[str, Any]:
        base = settings.psacc_url.rstrip("/")
        raw_trips = await asyncio.to_thread(self._http_get_json_sync, f"{base}/vehicles/trips")
        raw_charges = await asyncio.to_thread(self._http_get_json_sync, f"{base}/vehicles/chargings")

        trips: list[dict[str, Any]] = []
        if isinstance(raw_trips, list):
            for idx, t in enumerate(reversed(raw_trips[-50:])):
                dist = round(self._safe_float(t.get("distance"), 0.0), 1)
                cons_kwh = round(self._safe_float(t.get("consumption"), 0.0), 2)
                cons_100 = round(self._safe_float(t.get("consumption_km"), (cons_kwh / dist * 100) if dist > 0 else 0.0), 1)
                trips.append(
                    {
                        "id": idx + 1,
                        "started_at": str(t.get("start_at") or ""),
                        "ended_at": str(t.get("end_at") or ""),
                        "from_label": str(t.get("start_address") or "Start"),
                        "to_label": str(t.get("end_address") or "Destination"),
                        "distance_km": dist,
                        "energy_kwh": cons_kwh,
                        "consumption_kwh_100km": cons_100,
                        "avg_speed_kmh": round(self._safe_float(t.get("speed_average"), 0.0), 1),
                        "start_soc": self._safe_int(t.get("start_level"), 0),
                        "end_soc": self._safe_int(t.get("end_level"), 0),
                        "category": "Auto",
                    }
                )

        charges: list[dict[str, Any]] = []
        if isinstance(raw_charges, list):
            for idx, c in enumerate(reversed(raw_charges[-30:])):
                start_soc = self._safe_int(c.get("start_level"), 0)
                end_soc = self._safe_int(c.get("end_level"), start_soc)
                kwh = round(self._safe_float(c.get("kw"), max(0, end_soc - start_soc) / 100.0 * settings.battery_capacity_kwh), 1)
                cost = round(self._safe_float(c.get("price"), 0.0), 2)
                avg_p = round(cost / kwh, 2) if kwh > 0 and cost > 0 else 0.0
                charges.append(
                    {
                        "id": idx + 1,
                        "started_at": str(c.get("start_at") or ""),
                        "ended_at": str(c.get("stop_at") or ""),
                        "location": "Opladning (registreret)",
                        "energy_kwh": kwh,
                        "start_soc": start_soc,
                        "end_soc": end_soc,
                        "cost_dkk": cost,
                        "avg_price_dkk_kwh": avg_p,
                        "smart_charged": 0,
                    }
                )

        total_km = round(sum(t["distance_km"] for t in trips), 1)
        total_kwh = round(sum(t["energy_kwh"] for t in trips), 1)
        avg_cons = round((total_kwh / total_km) * 100, 1) if total_km > 0 else 0.0
        charged_kwh = round(sum(c["energy_kwh"] for c in charges), 1)
        total_cost = round(sum(c["cost_dkk"] for c in charges), 2)
        avg_price = round(total_cost / charged_kwh, 2) if charged_kwh > 0 else 0.0
        cost_per_km = round((avg_cons / 100.0) * avg_price, 2) if avg_cons > 0 else 0.0

        return {
            "source": "psacc",
            "stats": {
                "trip_count": len(trips),
                "total_km": total_km,
                "total_kwh": total_kwh,
                "avg_consumption_kwh_100km": avg_cons,
                "charged_kwh": charged_kwh,
                "total_charge_cost_dkk": total_cost,
                "avg_kwh_price_dkk": avg_price,
                "estimated_cost_per_km_dkk": cost_per_km,
            },
            "trips": trips,
            "charges": charges,
        }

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
        res = await asyncio.to_thread(self._http_get_json_sync, url)
        ok, err = self._check_psacc_result(res, "Wake-up")
        if not ok:
            return {"ok": False, "message": err}
        return {"ok": True, "message": "Wake-up sendt til bilen – status opdateres om få sekunder."}

    async def set_charge_now(self, settings: AppSettings, start: bool) -> dict[str, Any]:
        if settings.mode != "psacc":
            if start:
                self._demo_state["plugged"] = True
                self._demo_state["charging_status"] = "InProgress"
                if self._demo_state["soc"] >= settings.target_soc_default:
                    settings.target_soc_default = 100
                    save_settings(settings)
                msg = "Opladning startet (11 kW AC)."
            else:
                self._demo_state["charging_status"] = "Stopped"
                msg = "Opladning sat på pause."
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": msg}

        base = settings.psacc_url.rstrip("/")
        flag = 1 if start else 0
        url = f"{base}/charge_now/{urllib.parse.quote(settings.vin)}/{flag}"
        res = await asyncio.to_thread(self._http_get_json_sync, url, 20)
        ok, err = self._check_psacc_result(
            res,
            "Start opladning" if start else "Stop opladning",
            "tjek at ladekablet er sat i og bilen har dækning",
        )
        if not ok:
            return {"ok": False, "message": err}
        return {
            "ok": True,
            "message": "Start opladning sendt til bilen (kan tage 15–30 sek. før status opdaterer)."
            if start
            else "Stop opladning sendt til bilen (kan tage 15–30 sek. før status opdaterer).",
        }

    async def set_charge_control(
        self,
        settings: AppSettings,
        percentage: int,
        hour: int | None = None,
        minute: int | None = None,
    ) -> dict[str, Any]:
        percentage = max(50, min(100, percentage))
        settings.target_soc_default = percentage
        if hour is not None and minute is not None:
            settings.delayed_charge_hour = hour
            settings.delayed_charge_minute = minute
        save_settings(settings)

        if settings.mode != "psacc":
            self._demo_state["charge_limit_pct"] = percentage
            if hour is not None and minute is not None:
                self._demo_state["delayed_charge_hour"] = hour
                self._demo_state["delayed_charge_minute"] = minute
                msg = f"Ladeplan gemt: stop ved {percentage}%, start kl. {hour:02d}:{minute:02d}."
            else:
                msg = f"Ladegrænse gemt til {percentage}%."
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": msg}

        base = settings.psacc_url.rstrip("/")
        messages: list[str] = []

        # 1) Sæt ladegrænse (%) i PSACC
        cc_params = {"vin": settings.vin, "percentage": percentage}
        cc_url = f"{base}/charge_control?{urllib.parse.urlencode(cc_params)}"
        cc_res = await asyncio.to_thread(self._http_get_json_sync, cc_url, 20)
        ok_cc, err_cc = self._check_psacc_result(cc_res, "Ladegrænse")
        if ok_cc:
            messages.append(f"Ladegrænse sat til {percentage}%")
        else:
            messages.append(err_cc)

        # 2) Hvis starttidspunkt er valgt, send forsinket start-tidspunkt direkte til bilen via /charge_hour
        if hour is not None and minute is not None:
            ch_params = {"vin": settings.vin, "hour": hour, "minute": minute}
            ch_url = f"{base}/charge_hour?{urllib.parse.urlencode(ch_params)}"
            ch_res = await asyncio.to_thread(self._http_get_json_sync, ch_url, 20)
            ok_ch, err_ch = self._check_psacc_result(ch_res, "Forsinket ladestart")
            if ok_ch:
                messages.append(f"starttidspunkt kl. {hour:02d}:{minute:02d} sendt til bilen")
            else:
                messages.append(err_ch)
            return {"ok": ok_cc and ok_ch, "message": " · ".join(messages)}

        return {"ok": ok_cc, "message": " · ".join(messages)}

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
        res = await asyncio.to_thread(self._http_get_json_sync, url, 20)
        ok, err = self._check_psacc_result(
            res,
            "Forvarmning",
            "kræver min. 50% batteri på ë-C4 (hvis ikke tilsluttet lader) samt låste døre",
        )
        if not ok:
            return {"ok": False, "message": err}
        return {
            "ok": True,
            "message": "Forvarmning sendt til bilen (21°C – kan tage 15–30 sek. før status skifter)."
            if activate
            else "Stop forvarmning sendt til bilen.",
        }

    async def set_lock(self, settings: AppSettings, lock: bool) -> dict[str, Any]:
        if settings.mode != "psacc":
            self._demo_state["locked"] = lock
            self._demo_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            return {"ok": True, "message": "Døre er låst." if lock else "Døre er låst op."}

        base = settings.psacc_url.rstrip("/")
        flag = 1 if lock else 0
        url = f"{base}/lock_door/{urllib.parse.quote(settings.vin)}/{flag}"
        res = await asyncio.to_thread(self._http_get_json_sync, url, 20)
        ok, err = self._check_psacc_result(res, "Dørlås", "kræver aktivt Connect Plus / Remote Control")
        if not ok:
            return {"ok": False, "message": err}
        return {"ok": True, "message": "Låsekommando sendt til bilen." if lock else "Oplåsningskommando sendt."}

    async def trigger_horn(self, settings: AppSettings, count: int = 2) -> dict[str, Any]:
        if settings.mode != "psacc":
            return {"ok": True, "message": f"Horn aktiveret ({count} korte dyt) i Demo-tilstand."}
        base = settings.psacc_url.rstrip("/")
        url = f"{base}/horn/{urllib.parse.quote(settings.vin)}/{count}"
        res = await asyncio.to_thread(self._http_get_json_sync, url, 20)
        ok, err = self._check_psacc_result(res, "Horn", "kræver aktivt Connect Plus / Remote Control abonnement")
        if not ok:
            return {"ok": False, "message": err}
        return {"ok": True, "message": "Horn-kommando sendt til bilen."}

    async def trigger_lights(self, settings: AppSettings, duration: int = 10) -> dict[str, Any]:
        if settings.mode != "psacc":
            return {"ok": True, "message": f"Blinklys aktiveret i {duration} sek. i Demo-tilstand."}
        base = settings.psacc_url.rstrip("/")
        url = f"{base}/lights/{urllib.parse.quote(settings.vin)}/{duration}"
        res = await asyncio.to_thread(self._http_get_json_sync, url, 20)
        ok, err = self._check_psacc_result(res, "Blinklys", "kræver aktivt Connect Plus / Remote Control abonnement")
        if not ok:
            return {"ok": False, "message": err}
        return {"ok": True, "message": "Blinklys-kommando sendt til bilen."}


controller = VehicleController()
