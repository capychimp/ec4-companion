"""
AFIR (EU Article 20) DATEX II v3 live EV charger availability aggregator for Render.

Supports:
- Eco-Movement AFIR DATEX II (XML or JSON) via ECO_MOVEMENT_TOKEN
- Vejdirektoratet Dataudveksleren DATEX II feeds via VD_USERNAME / VD_PASSWORD (Basic Auth)
- Any public/keyless DATEX II static + dynamic URLs via AFIR_STATIC_URLS / AFIR_DYNAMIC_URLS

Caches static site coordinates for 6 hours and dynamic stall availability for 90 seconds,
serving instant <5 ms JSON lookups to all CapyDrive Android Auto clients with zero per-user API keys.
"""

from __future__ import annotations

import base64
import json
import math
import os
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


class AfirChargerHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sites: dict[str, dict[str, Any]] = {}        # site_id -> {lat, lon, name, operator, points: {pt_id: {kw}}}
        self._point_to_site: dict[str, str] = {}            # point_id -> site_id
        self._point_status: dict[str, str] = {}             # point_id -> available|occupied|out_of_service|unknown
        self._point_price_dkk: dict[str, float] = {}        # point_id -> ad-hoc kr/kWh (incl. VAT)
        self._last_static_ms: float = 0.0
        self._last_dynamic_ms: float = 0.0
        self._last_error: str = ""
        self._static_ttl_s = 6 * 3600.0
        self._dynamic_ttl_s = 90.0

    def _split_urls(self, env_name: str) -> list[str]:
        raw = os.getenv(env_name, "").strip()
        if not raw:
            return []
        return [u.strip() for u in raw.split(",") if u.strip().startswith("http")]

    def _headers_for_url(self, url: str) -> dict[str, str]:
        headers = {"User-Agent": "CapyDrive-AFIR/1.0", "Accept": "application/json, application/xml, text/xml, */*"}
        eco_tok = os.getenv("ECO_MOVEMENT_TOKEN", "").strip()
        vd_user = os.getenv("VD_USERNAME", "").strip()
        vd_pass = os.getenv("VD_PASSWORD", "").strip()
        lower = url.lower()
        if eco_tok and ("eco-movement" in lower or "ecomovement" in lower):
            headers["Authorization"] = eco_tok if eco_tok.lower().startswith("bearer ") else f"Bearer {eco_tok}"
            headers["X-API-Key"] = eco_tok
        elif vd_user and vd_pass and ("dataudveksler" in lower or "vd.dk" in lower):
            b64 = base64.b64encode(f"{vd_user}:{vd_pass}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {b64}"
        elif eco_tok:
            headers["Authorization"] = eco_tok if eco_tok.lower().startswith("bearer ") else f"Bearer {eco_tok}"
        return headers

    def _fetch(self, url: str, timeout: int = 25) -> bytes:
        req = urllib.request.Request(url, headers=self._headers_for_url(url))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def _normalize_status(self, raw: str) -> str:
        s = (raw or "").strip().lower()
        if s in ("available", "free", "operative"):
            return "available"
        if s in ("charging", "occupied", "reserved", "inuse", "in_use", "busy"):
            return "occupied"
        if s in ("outoforder", "out_of_order", "outofservice", "out_of_service", "inoperative", "removed", "faulted"):
            return "out_of_service"
        return "unknown"

    def _parse_static_xml(self, data: bytes) -> None:
        root = ET.fromstring(data)
        for elem in root.iter():
            if _local_name(elem.tag) != "energyInfrastructureSite":
                continue
            site_id = elem.attrib.get("id") or ""
            lat = lon = None
            name = ""
            operator = ""
            points: dict[str, dict[str, Any]] = {}

            for child in elem.iter():
                ln = _local_name(child.tag)
                if ln == "latitude" and lat is None:
                    try:
                        lat = float((child.text or "").strip())
                    except ValueError:
                        pass
                elif ln == "longitude" and lon is None:
                    try:
                        lon = float((child.text or "").strip())
                    except ValueError:
                        pass
                elif ln == "value" and not name and child.text:
                    name = child.text.strip()
                elif ln == "nationalOrganisationNumber" and not operator and child.text:
                    operator = child.text.strip()
                elif ln in ("energyInfrastructureStation", "refillPoint", "electricChargingPoint"):
                    pid = child.attrib.get("id") or ""
                    if pid:
                        kw = 0
                        for sub in child.iter():
                            if _local_name(sub.tag) in ("maxPowerAtSocket", "maximumPower", "power"):
                                try:
                                    v = float((sub.text or "").strip())
                                    if v > 1000:
                                        v /= 1000.0
                                    kw = max(kw, int(round(v)))
                                except ValueError:
                                    pass
                        points[pid] = {"kw": kw}

            if lat is not None and lon is not None and (site_id or points):
                sid = site_id or f"{lat:.5f},{lon:.5f}"
                if not points:
                    points[sid] = {"kw": 50}
                self._sites[sid] = {
                    "lat": lat,
                    "lon": lon,
                    "name": name or sid,
                    "operator": operator,
                    "points": points,
                }
                for pid in points:
                    self._point_to_site[pid] = sid

    def _parse_dynamic_xml(self, data: bytes) -> None:
        root = ET.fromstring(data)
        for elem in root.iter():
            ln = _local_name(elem.tag)
            if ln in ("refillPointStatus", "electricChargingPointStatus", "energyInfrastructureStationStatus"):
                pid = ""
                status_val = ""
                price_val = None
                currency = "DKK"
                for child in elem.iter():
                    cln = _local_name(child.tag)
                    if cln in ("reference", "refillPointReference", "energyInfrastructureStationReference"):
                        pid = child.attrib.get("id") or pid
                    elif cln == "status" and child.text:
                        status_val = child.text.strip()
                    elif cln in ("currency", "currencyCode") and child.text:
                        currency = child.text.strip().upper()
                    elif cln in ("adHocPrice", "price", "energyRate", "rate", "amount") and child.text and price_val is None:
                        try:
                            v = float(child.text.strip().replace(",", "."))
                            if 0.1 < v < 50.0:
                                price_val = v
                        except ValueError:
                            pass
                if not pid:
                    pid = elem.attrib.get("id") or ""
                if pid and status_val:
                    self._point_status[pid] = self._normalize_status(status_val)
                if pid and price_val is not None:
                    dkk = price_val * 7.46 if currency == "EUR" else price_val
                    if 0.5 <= dkk <= 20.0:
                        self._point_price_dkk[pid] = round(dkk, 2)

    def _parse_json_payload(self, data: bytes, is_dynamic: bool) -> None:
        obj = json.loads(data.decode("utf-8", "ignore"))
        items = obj if isinstance(obj, list) else (
            obj.get("data")
            or obj.get("locations")
            or obj.get("sites")
            or obj.get("energyInfrastructureSite")
            or obj.get("statuses")
            or []
        )
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            if not is_dynamic:
                coords = item.get("coordinates") or {}
                lat = item.get("lat") or item.get("latitude") or coords.get("latitude")
                lon = item.get("lon") or item.get("longitude") or coords.get("longitude")
                if lat is None or lon is None:
                    continue
                sid = str(item.get("id") or f"{float(lat):.5f},{float(lon):.5f}")
                points: dict[str, dict[str, Any]] = {}
                for evse in item.get("evses") or item.get("points") or []:
                    if not isinstance(evse, dict):
                        continue
                    pid = str(evse.get("uid") or evse.get("evse_id") or evse.get("id") or "")
                    if not pid:
                        continue
                    kw = int(round(float(evse.get("max_power_kw") or evse.get("power_kw") or 0)))
                    for conn in evse.get("connectors") or []:
                        if isinstance(conn, dict):
                            p = float(conn.get("max_electric_power") or 0)
                            if p > 1000:
                                p /= 1000.0
                            kw = max(kw, int(round(p)))
                    points[pid] = {"kw": kw}
                    if evse.get("status"):
                        self._point_status[pid] = self._normalize_status(str(evse["status"]))
                    raw_p = evse.get("price_dkk_kwh") or evse.get("ad_hoc_price") or evse.get("price")
                    if raw_p is not None:
                        try:
                            pv = float(raw_p)
                            if 0.5 <= pv <= 20.0:
                                self._point_price_dkk[pid] = round(pv, 2)
                        except (ValueError, TypeError):
                            pass
                if not points:
                    points[sid] = {"kw": int(item.get("power_kw") or 50)}
                self._sites[sid] = {
                    "lat": float(lat),
                    "lon": float(lon),
                    "name": str(item.get("name") or sid),
                    "operator": str((item.get("operator") or {}).get("name") if isinstance(item.get("operator"), dict) else (item.get("operator") or "")),
                    "points": points,
                }
                for pid in points:
                    self._point_to_site[pid] = sid
            else:
                pid = str(item.get("id") or item.get("uid") or item.get("evse_id") or "")
                st = str(item.get("status") or "")
                if pid and st:
                    self._point_status[pid] = self._normalize_status(st)
                raw_p = item.get("price_dkk_kwh") or item.get("ad_hoc_price") or item.get("price")
                if pid and raw_p is not None:
                    try:
                        pv = float(raw_p)
                        if 0.5 <= pv <= 20.0:
                            self._point_price_dkk[pid] = round(pv, 2)
                    except (ValueError, TypeError):
                        pass

    def refresh_if_needed(self, force: bool = False) -> None:
        now = time.time()
        static_urls = self._split_urls("AFIR_STATIC_URLS")
        dynamic_urls = self._split_urls("AFIR_DYNAMIC_URLS")
        if not static_urls and not dynamic_urls:
            return

        with self._lock:
            need_static = force or (now - self._last_static_ms > self._static_ttl_s) or not self._sites
            need_dynamic = force or (now - self._last_dynamic_ms > self._dynamic_ttl_s)

        if need_static and static_urls:
            for url in static_urls:
                try:
                    raw = self._fetch(url)
                    with self._lock:
                        if raw.lstrip().startswith((b"{", b"[")):
                            self._parse_json_payload(raw, is_dynamic=False)
                        else:
                            self._parse_static_xml(raw)
                        self._last_static_ms = time.time()
                        self._last_error = ""
                except Exception as exc:
                    with self._lock:
                        self._last_error = f"static({url}): {exc}"

        if need_dynamic and dynamic_urls:
            for url in dynamic_urls:
                try:
                    raw = self._fetch(url)
                    with self._lock:
                        if raw.lstrip().startswith((b"{", b"[")):
                            self._parse_json_payload(raw, is_dynamic=True)
                        else:
                            self._parse_dynamic_xml(raw)
                        self._last_dynamic_ms = time.time()
                        self._last_error = ""
                except Exception as exc:
                    with self._lock:
                        self._last_error = f"dynamic({url}): {exc}"

    def query_availability(
        self,
        lat: float,
        lon: float,
        radius_km: float = 1.5,
        min_kw: int = 0,
        operator: str = "",
    ) -> dict[str, Any]:
        self.refresh_if_needed(force=False)
        with self._lock:
            best_site = None
            best_dist = 1e9
            op_low = (operator or "").strip().lower()
            for site in self._sites.values():
                d = _haversine_km(lat, lon, site["lat"], site["lon"])
                if d > radius_km:
                    continue
                if op_low and site.get("operator") and op_low not in site["operator"].lower() and op_low not in site["name"].lower():
                    d += 0.4
                if d < best_dist:
                    best_dist = d
                    best_site = site

            if not best_site:
                return {
                    "ok": True,
                    "found": False,
                    "configured": bool(self._split_urls("AFIR_STATIC_URLS") or self._split_urls("AFIR_DYNAMIC_URLS")),
                    "sites_loaded": len(self._sites),
                }

            avail = occ = oos = total = known = 0
            prices: list[float] = []
            for pid, meta in best_site["points"].items():
                if min_kw > 0 and meta.get("kw", 0) > 0 and meta["kw"] < min_kw:
                    continue
                total += 1
                st = self._point_status.get(pid, "unknown")
                if st == "available":
                    avail += 1
                    known += 1
                elif st == "occupied":
                    occ += 1
                    known += 1
                elif st == "out_of_service":
                    oos += 1
                    known += 1
                if pid in self._point_price_dkk:
                    prices.append(self._point_price_dkk[pid])

            return {
                "ok": True,
                "found": total > 0,
                "name": best_site["name"],
                "available": avail,
                "occupied": occ,
                "out_of_service": oos,
                "total": total,
                "has_live": known > 0,
                "price_dkk_kwh": min(prices) if prices else None,
                "source": "AFIR (Dataudveksleren / Eco-Movement)",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }

    def status_summary(self) -> dict[str, Any]:
        static_urls = self._split_urls("AFIR_STATIC_URLS")
        dynamic_urls = self._split_urls("AFIR_DYNAMIC_URLS")
        with self._lock:
            return {
                "ok": True,
                "eco_movement_token_set": bool(os.getenv("ECO_MOVEMENT_TOKEN", "").strip()),
                "vd_service_account_set": bool(os.getenv("VD_USERNAME", "").strip() and os.getenv("VD_PASSWORD", "").strip()),
                "static_feeds": len(static_urls),
                "dynamic_feeds": len(dynamic_urls),
                "sites_loaded": len(self._sites),
                "live_points_loaded": len(self._point_status),
                "last_error": self._last_error,
            }


afir_hub = AfirChargerHub()
