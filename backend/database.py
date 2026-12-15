from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR

DB_PATH = DATA_DIR / "ec4.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                from_label TEXT NOT NULL,
                to_label TEXT NOT NULL,
                distance_km REAL NOT NULL,
                energy_kwh REAL NOT NULL,
                avg_speed_kmh REAL NOT NULL,
                start_soc INTEGER NOT NULL,
                end_soc INTEGER NOT NULL,
                ambient_temp_c REAL DEFAULT 8.0,
                category TEXT DEFAULT 'Privat'
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS charges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                location TEXT NOT NULL,
                energy_kwh REAL NOT NULL,
                start_soc INTEGER NOT NULL,
                end_soc INTEGER NOT NULL,
                cost_dkk REAL NOT NULL,
                avg_price_dkk_kwh REAL NOT NULL,
                smart_charged INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS command_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                command TEXT NOT NULL,
                detail TEXT NOT NULL,
                status TEXT NOT NULL
            )
            """
        )

        # Seed realistic Danish trips & charges if empty (so the logbook is immediately useful)
        trip_count = conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0]
        if trip_count == 0:
            now = datetime.now()
            sample_trips = [
                (
                    (now - timedelta(hours=5, minutes=40)).isoformat(timespec="minutes"),
                    (now - timedelta(hours=5, minutes=12)).isoformat(timespec="minutes"),
                    "Roskilde",
                    "København Ø",
                    34.8,
                    5.6,
                    74.5,
                    80,
                    68,
                    6.5,
                    "Erhverv",
                ),
                (
                    (now - timedelta(days=1, hours=2)).isoformat(timespec="minutes"),
                    (now - timedelta(days=1, hours=1, minutes=25)).isoformat(timespec="minutes"),
                    "København Ø",
                    "Roskilde",
                    35.2,
                    5.9,
                    60.3,
                    68,
                    55,
                    5.0,
                    "Erhverv",
                ),
                (
                    (now - timedelta(days=2, hours=6)).isoformat(timespec="minutes"),
                    (now - timedelta(days=2, hours=5, minutes=42)).isoformat(timespec="minutes"),
                    "Roskilde",
                    "Høje Taastrup",
                    14.6,
                    2.2,
                    48.6,
                    72,
                    67,
                    7.5,
                    "Privat",
                ),
                (
                    (now - timedelta(days=4, hours=3)).isoformat(timespec="minutes"),
                    (now - timedelta(days=4, hours=1, minutes=48)).isoformat(timespec="minutes"),
                    "Roskilde",
                    "Odense C",
                    131.4,
                    23.8,
                    109.5,
                    95,
                    43,
                    4.0,
                    "Privat",
                ),
                (
                    (now - timedelta(days=6, hours=4)).isoformat(timespec="minutes"),
                    (now - timedelta(days=6, hours=3, minutes=30)).isoformat(timespec="minutes"),
                    "Roskilde",
                    "Køge",
                    28.1,
                    4.3,
                    56.2,
                    82,
                    73,
                    8.0,
                    "Privat",
                ),
            ]
            conn.executemany(
                """
                INSERT INTO trips (
                    started_at, ended_at, from_label, to_label, distance_km,
                    energy_kwh, avg_speed_kmh, start_soc, end_soc, ambient_temp_c, category
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                sample_trips,
            )

        charge_count = conn.execute("SELECT COUNT(*) FROM charges").fetchone()[0]
        if charge_count == 0:
            now = datetime.now()
            sample_charges = [
                (
                    (now - timedelta(days=1, hours=16)).isoformat(timespec="minutes"),
                    (now - timedelta(days=1, hours=13)).isoformat(timespec="minutes"),
                    "Hjemmelader (11 kW)",
                    24.5,
                    27,
                    80,
                    36.75,
                    1.50,
                    1,
                ),
                (
                    (now - timedelta(days=4, hours=1)).isoformat(timespec="minutes"),
                    (now - timedelta(days=4, minutes=32)).isoformat(timespec="minutes"),
                    "Clever Lynlader, Odense",
                    26.1,
                    24,
                    80,
                    91.09,
                    3.49,
                    0,
                ),
                (
                    (now - timedelta(days=7, hours=18)).isoformat(timespec="minutes"),
                    (now - timedelta(days=7, hours=15)).isoformat(timespec="minutes"),
                    "Hjemmelader (11 kW)",
                    21.8,
                    33,
                    80,
                    30.08,
                    1.38,
                    1,
                ),
            ]
            conn.executemany(
                """
                INSERT INTO charges (
                    started_at, ended_at, location, energy_kwh,
                    start_soc, end_soc, cost_dkk, avg_price_dkk_kwh, smart_charged
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                sample_charges,
            )


def list_trips(limit: int = 30) -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM trips ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        dist = max(item["distance_km"], 0.1)
        item["consumption_kwh_100km"] = round((item["energy_kwh"] / dist) * 100, 1)
        result.append(item)
    return result


def add_trip(payload: dict[str, Any]) -> dict[str, Any]:
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO trips (
                started_at, ended_at, from_label, to_label, distance_km,
                energy_kwh, avg_speed_kmh, start_soc, end_soc, ambient_temp_c, category
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload["started_at"],
                payload["ended_at"],
                payload["from_label"],
                payload["to_label"],
                payload["distance_km"],
                payload["energy_kwh"],
                payload.get("avg_speed_kmh", 65.0),
                payload["start_soc"],
                payload["end_soc"],
                payload.get("ambient_temp_c", 7.0),
                payload.get("category", "Privat"),
            ),
        )
        row = conn.execute("SELECT * FROM trips WHERE id = ?", (cur.lastrowid,)).fetchone()
    item = dict(row)
    item["consumption_kwh_100km"] = round((item["energy_kwh"] / max(item["distance_km"], 0.1)) * 100, 1)
    return item


def list_charges(limit: int = 20) -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM charges ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_trip_stats() -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS trip_count,
                COALESCE(SUM(distance_km), 0) AS total_km,
                COALESCE(SUM(energy_kwh), 0) AS total_kwh,
                COALESCE(AVG(avg_speed_kmh), 0) AS avg_speed
            FROM trips
            """
        ).fetchone()
        charge_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(energy_kwh), 0) AS charged_kwh,
                COALESCE(SUM(cost_dkk), 0) AS total_cost_dkk
            FROM charges
            """
        ).fetchone()

    total_km = float(row["total_km"])
    total_kwh = float(row["total_kwh"])
    avg_consumption = round((total_kwh / total_km) * 100, 1) if total_km > 0 else 0.0
    charged_kwh = float(charge_row["charged_kwh"])
    total_cost = float(charge_row["total_cost_dkk"])
    avg_kwh_cost = round(total_cost / charged_kwh, 2) if charged_kwh > 0 else 0.0
    cost_per_km = round((avg_consumption / 100.0) * avg_kwh_cost, 2) if avg_consumption > 0 else 0.0

    return {
        "trip_count": int(row["trip_count"]),
        "total_km": round(total_km, 1),
        "total_kwh": round(total_kwh, 1),
        "avg_consumption_kwh_100km": avg_consumption,
        "avg_speed_kmh": round(float(row["avg_speed"]), 1),
        "charged_kwh": round(charged_kwh, 1),
        "total_charge_cost_dkk": round(total_cost, 2),
        "avg_kwh_price_dkk": avg_kwh_cost,
        "estimated_cost_per_km_dkk": cost_per_km,
    }


def log_command(command: str, detail: str, status: str = "ok") -> dict[str, Any]:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO command_log (created_at, command, detail, status) VALUES (?, ?, ?, ?)",
            (now, command, detail, status),
        )
        row = conn.execute("SELECT * FROM command_log WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def list_command_log(limit: int = 15) -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM command_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]
