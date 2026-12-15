from __future__ import annotations

import json
import os
from pathlib import Path
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_PATH = DATA_DIR / "settings.json"


class ClimateSchedule(BaseModel):
    id: str
    label: str = "Morgenafgang"
    time: str = "07:00"  # HH:MM dansk tid
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])  # 0=Man .. 6=Søn
    enabled: bool = False


class AppSettings(BaseModel):
    mode: str = Field(default=os.getenv("EC4_MODE", "demo"), description="'demo' eller 'psacc'")
    psacc_url: str = Field(default=os.getenv("PSACC_URL", "http://127.0.0.1:5000"))
    vin: str = Field(default=os.getenv("EC4_VIN", "VR7BCZKXCME012345"))
    car_name: str = Field(default=os.getenv("EC4_NAME", "Min Citroën ë-C4"))
    battery_capacity_kwh: float = Field(default=46.3, ge=20.0, le=100.0)
    charger_power_kw: float = Field(default=11.0, ge=1.4, le=22.0)
    price_area: str = Field(default=os.getenv("EC4_PRICE_AREA", "DK2"))  # DK1 (Vest) eller DK2 (Øst)
    include_tariffs_vat: bool = Field(default=True)
    tariff_dkk_kwh: float = Field(default=0.95, ge=0.0, le=5.0)
    wakeup_cooldown_sec: int = Field(default=600, ge=60, le=3600)
    target_soc_default: int = Field(default=80, ge=50, le=100)
    departure_time_default: str = Field(default="07:00")
    delayed_charge_hour: int | None = Field(default=None)
    delayed_charge_minute: int | None = Field(default=None)
    climate_schedules: list[ClimateSchedule] = Field(
        default_factory=lambda: [
            ClimateSchedule(id="morning", label="Morgen (hverdage)", time="07:00", days=[0, 1, 2, 3, 4], enabled=False),
            ClimateSchedule(id="afternoon", label="Eftermiddag", time="16:00", days=[0, 1, 2, 3, 4], enabled=False),
        ]
    )


def load_settings() -> AppSettings:
    if SETTINGS_PATH.exists():
        try:
            raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            return AppSettings(**raw)
        except Exception:
            pass
    settings = AppSettings()
    save_settings(settings)
    return settings


def save_settings(settings: AppSettings) -> AppSettings:
    SETTINGS_PATH.write_text(
        json.dumps(settings.model_dump(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return settings
