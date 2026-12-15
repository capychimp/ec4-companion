from __future__ import annotations

import asyncio
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from .config import AppSettings

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 900  # 15 minutter — respekterer Energi Data Service rate limits


def _apply_tariffs(spot_dkk_kwh: float, settings: AppSettings) -> float:
    if not settings.include_tariffs_vat:
        return round(spot_dkk_kwh, 2)
    return round((spot_dkk_kwh + settings.tariff_dkk_kwh) * 1.25, 2)


def _fetch_energidataservice_sync(price_area: str) -> tuple[list[dict[str, Any]], str]:
    """Henter timepriser fra Energinets åbne API (DayAheadPrices med fallback til Elspotprices)."""
    area = "DK1" if price_area.upper() == "DK1" else "DK2"
    filter_json = urllib.parse.quote(json.dumps({"PriceArea": [area]}))

    # 1) Prøv DayAheadPrices (nyere Energinet dataset)
    urls = [
        (
            f"https://api.energidataservice.dk/dataset/DayAheadPrices?start=StartOfDay&filter={filter_json}&sort=TimeDK%20ASC&limit=192",
            "Energi Data Service (DayAheadPrices)",
            "TimeDK",
            "DayAheadPriceDKK",
        ),
        (
            f"https://api.energidataservice.dk/dataset/Elspotprices?start=StartOfDay&filter={filter_json}&sort=HourDK%20ASC&limit=48",
            "Energi Data Service (Elspotprices)",
            "HourDK",
            "SpotPriceDKK",
        ),
    ]

    for url, source_label, time_col, price_col in urls:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "ec4-companion-app/1.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            records = data.get("records") or []
            if not records:
                continue

            # Aggreger evt. 15-min værdier til hele timer (gennemsnit pr. time)
            hourly_buckets: dict[str, list[float]] = {}
            for rec in records:
                ts = rec.get(time_col)
                raw_price = rec.get(price_col)
                if not ts or raw_price is None:
                    continue
                hour_key = ts[:13] + ":00"  # YYYY-MM-DDTHH:00
                hourly_buckets.setdefault(hour_key, []).append(float(raw_price) / 1000.0)

            if hourly_buckets:
                parsed = [
                    {"hour_dk": hk, "spot_dkk_kwh": round(sum(vals) / len(vals), 3)}
                    for hk, vals in sorted(hourly_buckets.items())
                ]
                return parsed, source_label
        except Exception:
            continue

    # 2) Fallback: realistisk dansk vinter-spotpriskurve (hvis offline/blokeret)
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    start_day = now.replace(hour=0)
    # Typisk dansk profil (kr/kWh spot ekskl. moms): billigst kl. 01-05, dyrest kl. 17-20
    profile = [
        0.42, 0.34, 0.28, 0.25, 0.29, 0.45,
        0.78, 1.05, 1.12, 0.94, 0.82, 0.75,
        0.68, 0.65, 0.72, 0.89, 1.18, 1.62,
        1.54, 1.28, 0.98, 0.76, 0.58, 0.46,
    ]
    area_offset = -0.04 if area == "DK1" else 0.03
    fallback: list[dict[str, Any]] = []
    for offset_h in range(36):
        dt = start_day + timedelta(hours=offset_h)
        base = profile[dt.hour] + area_offset
        if offset_h >= 24:
            base = max(0.18, base * 0.94)
        fallback.append({"hour_dk": dt.strftime("%Y-%m-%dT%H:00"), "spot_dkk_kwh": round(base, 3)})
    return fallback, f"Estimeret {area}-kurve (offline fallback)"


async def get_electricity_prices(settings: AppSettings) -> dict[str, Any]:
    area = "DK1" if settings.price_area.upper() == "DK1" else "DK2"
    cache_key = f"{area}:{settings.include_tariffs_vat}:{settings.tariff_dkk_kwh}"
    now_ts = time.time()

    cached = _CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) < _CACHE_TTL_SEC:
        return cached[1]

    raw_hours, source = await asyncio.to_thread(_fetch_energidataservice_sync, area)
    current_hour_str = datetime.now().strftime("%Y-%m-%dT%H:00")

    hours = []
    for item in raw_hours:
        total = _apply_tariffs(item["spot_dkk_kwh"], settings)
        hours.append(
            {
                "hour_dk": item["hour_dk"],
                "label": item["hour_dk"][11:16],
                "date": item["hour_dk"][:10],
                "spot_dkk_kwh": round(item["spot_dkk_kwh"], 2),
                "total_dkk_kwh": total,
                "is_current": item["hour_dk"] == current_hour_str,
            }
        )

    prices = [h["total_dkk_kwh"] for h in hours] or [1.5]
    current_entry = next((h for h in hours if h["is_current"]), hours[0] if hours else None)
    min_entry = min(hours, key=lambda h: h["total_dkk_kwh"]) if hours else None
    max_entry = max(hours, key=lambda h: h["total_dkk_kwh"]) if hours else None

    result = {
        "price_area": area,
        "include_tariffs_vat": settings.include_tariffs_vat,
        "tariff_dkk_kwh": settings.tariff_dkk_kwh,
        "source": source,
        "current_price_dkk_kwh": current_entry["total_dkk_kwh"] if current_entry else None,
        "min_price_dkk_kwh": min_entry["total_dkk_kwh"] if min_entry else None,
        "min_hour_label": min_entry["label"] if min_entry else None,
        "max_price_dkk_kwh": max_entry["total_dkk_kwh"] if max_entry else None,
        "avg_price_dkk_kwh": round(sum(prices) / len(prices), 2),
        "hours": hours,
    }
    _CACHE[cache_key] = (now_ts, result)
    return result


async def compute_smart_charge_plan(
    settings: AppSettings,
    current_soc: int,
    target_soc: int,
    departure_time: str,
) -> dict[str, Any]:
    price_data = await get_electricity_prices(settings)
    hours = price_data["hours"]

    delta_pct = max(0, target_soc - current_soc)
    # Medregn ca. 10% ladetab ved AC-ladning
    needed_kwh = round((delta_pct / 100.0) * settings.battery_capacity_kwh * 1.10, 1)
    needed_hours = max(1, math.ceil(needed_kwh / max(settings.charger_power_kw, 1.4))) if delta_pct > 0 else 0

    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    try:
        dep_h, dep_m = [int(x) for x in departure_time.split(":")]
    except Exception:
        dep_h, dep_m = 7, 0

    dep_dt = now.replace(hour=dep_h, minute=0)
    if dep_dt <= now + timedelta(hours=1):
        dep_dt += timedelta(days=1)

    eligible = []
    for h in hours:
        try:
            h_dt = datetime.strptime(h["hour_dk"], "%Y-%m-%dT%H:%M")
        except Exception:
            continue
        if now <= h_dt < dep_dt:
            eligible.append((h_dt, h))

    if needed_hours == 0 or not eligible:
        return {
            "needed_kwh": needed_kwh,
            "needed_hours": needed_hours,
            "departure_time": f"{dep_h:02d}:{dep_m:02d}",
            "recommended_start": None,
            "recommended_end": None,
            "selected_hours": [],
            "estimated_cost_dkk": 0.0,
            "immediate_cost_dkk": 0.0,
            "savings_dkk": 0.0,
            "avg_selected_price_dkk_kwh": 0.0,
            "note": "Batteriet er allerede på eller over dit mål." if needed_hours == 0 else "Ingen prisdata i vinduet.",
        }

    window = min(needed_hours, len(eligible))

    # Find billigste sammenhængende ladevindue (Citroën ë-C4 understøtter forsinket start-tidspunkt)
    best_slice = eligible[:window]
    best_avg = sum(item[1]["total_dkk_kwh"] for item in best_slice) / window
    for i in range(len(eligible) - window + 1):
        candidate = eligible[i : i + window]
        cand_avg = sum(item[1]["total_dkk_kwh"] for item in candidate) / window
        if cand_avg < best_avg:
            best_avg = cand_avg
            best_slice = candidate

    immediate_slice = eligible[:window]
    immediate_avg = sum(item[1]["total_dkk_kwh"] for item in immediate_slice) / window

    est_cost = round(needed_kwh * best_avg, 2)
    imm_cost = round(needed_kwh * immediate_avg, 2)
    savings = round(max(0.0, imm_cost - est_cost), 2)

    start_dt = best_slice[0][0]
    end_dt = best_slice[-1][0] + timedelta(hours=1)

    return {
        "needed_kwh": needed_kwh,
        "needed_hours": window,
        "departure_time": f"{dep_h:02d}:{dep_m:02d}",
        "recommended_start": start_dt.strftime("%H:%M"),
        "recommended_start_hour": start_dt.hour,
        "recommended_start_minute": 0,
        "recommended_end": end_dt.strftime("%H:%M"),
        "selected_hours": [item[1]["hour_dk"] for item in best_slice],
        "estimated_cost_dkk": est_cost,
        "immediate_cost_dkk": imm_cost,
        "savings_dkk": savings,
        "avg_selected_price_dkk_kwh": round(best_avg, 2),
        "note": f"Billigste sammenhængende vindue før kl. {dep_h:02d}:{dep_m:02d}",
    }
