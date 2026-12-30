"""SCE NEM TOU-D-PRIME Solar-First Charging Optimizer for EcoFlow SHP2 + 3x DELTA Pro Ultra.

Computes the exact minimum AC grid charging rate (Watts) every 15 minutes during the
daytime recharge window (default 8:00 AM–4:00 PM, configurable e.g. 10:00 AM–4:00 PM)
so the 55.3 kWh battery bank finishes right at Target SOC (default 95%) by 4:00 PM
after subtracting projected remaining EcoFlow DC solar input scaled by live cloud cover
from the free Open-Meteo API (configured via WEATHER_LAT / WEATHER_LON in .env).

Hard TOU-D-PRIME guardrails:
- NEVER charges from the grid during Peak hours (4:00 PM–9:00 PM).
- NEVER charges from the grid during Overnight hours (9:00 PM–8:00 AM).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

import requests

# Default Open-Meteo coordinates (override privately via .env)
DEFAULT_WEATHER_LAT = 34.0522
DEFAULT_WEATHER_LON = -118.2437
DEFAULT_WEATHER_TZ = "America/Los_Angeles"
DEFAULT_WEATHER_LOCATION = "Southern California"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

# EcoFlow 3x DELTA Pro Ultra system defaults
DEFAULT_USABLE_CAPACITY_KWH = 55.3
DEFAULT_TARGET_SOC = 95.0
DEFAULT_BACKUP_RESERVE_SOC = 20.0
DEFAULT_MAX_GRID_CHARGE_W = 7200.0
ECOFLOW_DC_SOLAR_RATED_W = 6400.0
INTERVAL_MINUTES = 15
CHARGE_STEP_W = 50.0

# SCE TOU-D-PRIME schedule boundaries
DAYTIME_START = time(8, 0)
PEAK_START = time(16, 0)
PEAK_END = time(21, 0)

DEFAULT_RECHARGE_START = time(8, 0)
DEFAULT_RECHARGE_END = time(16, 0)

# Normalized clear-sky DC solar generation shape by local hour (0..1)
CLEAR_SKY_FRACTION: dict[int, float] = {
    0: 0.0,
    1: 0.0,
    2: 0.0,
    3: 0.0,
    4: 0.0,
    5: 0.0,
    6: 0.03,
    7: 0.18,
    8: 0.40,
    9: 0.62,
    10: 0.80,
    11: 0.94,
    12: 1.00,
    13: 0.96,
    14: 0.85,
    15: 0.68,
    16: 0.46,
    17: 0.22,
    18: 0.06,
    19: 0.0,
    20: 0.0,
    21: 0.0,
    22: 0.0,
    23: 0.0,
}

# Reference clear-sky GHI (W/m^2) by local hour
CLEAR_SKY_GHI_WM2: dict[int, float] = {
    hr: round(frac * 880.0, 1) for hr, frac in CLEAR_SKY_FRACTION.items()
}


@dataclass
class TouPeriod:
    """SCE TOU-D-PRIME rate period classification."""

    name: str  # "Super Off-Peak" | "Off-Peak" | "Peak"
    season: str  # "Winter" | "Summer"
    window_text: str
    is_peak: bool
    is_overnight: bool
    grid_charging_permitted: bool


@dataclass
class WeatherForecast:
    """Live Open-Meteo or simulated cloud cover / irradiance data."""

    cloud_cover_pct: float
    shortwave_radiation_wm2: float
    solar_transmission: float
    hourly_cloud_cover: dict[int, float]
    hourly_shortwave_wm2: dict[int, float]
    hourly_transmission: dict[int, float]
    source: str
    fetched_at: str
    location_name: str = DEFAULT_WEATHER_LOCATION


@dataclass
class ChargePlanResult:
    """Output of a single 15-minute TOU-D-PRIME solar-first charge calculation."""

    tou_period: TouPeriod
    target_grid_charge_w: float
    live_dc_solar_w: float
    remaining_kwh_needed: float
    projected_remaining_solar_kwh: float
    net_grid_kwh_needed: float
    remaining_window_hours: float
    projected_4pm_soc_pct: float
    projected_4pm_soc_solar_only_pct: float
    usable_evening_kwh: float
    in_recharge_window: bool
    grid_blocked_reason: str | None
    inverter_clamped: bool
    interval_minutes: int
    reason: str


def cloud_cover_to_transmission(cloud_cover_pct: float) -> float:
    """Convert cloud cover (%) to solar transmission factor using Kasten-Czeplak.

    - 0% clouds   -> 1.00
    - 50% clouds  -> 0.93
    - 75% clouds  -> 0.72
    - 90% clouds  -> 0.48
    - 100% clouds -> 0.25 (diffuse daylight)
    """
    cc = max(0.0, min(100.0, float(cloud_cover_pct)))
    return round(max(0.20, 1.0 - 0.75 * ((cc / 100.0) ** 3.4)), 3)


def get_tou_d_prime_period(dt: datetime) -> TouPeriod:
    """Classify a local datetime under SCE's TOU-D-PRIME rate plan.

    - Summer (Jun 1 – Sep 30):
        Peak: 4:00 PM – 9:00 PM
        Off-Peak: 9:00 PM – 4:00 PM (daytime & overnight)
    - Winter (Oct 1 – May 31):
        Peak: 4:00 PM – 9:00 PM
        Super Off-Peak: 8:00 AM – 4:00 PM
        Off-Peak: 9:00 PM – 8:00 AM (overnight)

    Grid charging is strictly prohibited during Peak (4–9 PM) and Overnight (9 PM–8 AM).
    """
    is_summer = 6 <= dt.month <= 9
    season = "Summer" if is_summer else "Winter"
    t = dt.time()

    if PEAK_START <= t < PEAK_END:
        return TouPeriod(
            name="Peak",
            season=season,
            window_text="4:00 PM – 9:00 PM",
            is_peak=True,
            is_overnight=False,
            grid_charging_permitted=False,
        )

    if t >= PEAK_END or t < DAYTIME_START:
        return TouPeriod(
            name="Off-Peak",
            season=season,
            window_text="9:00 PM – 8:00 AM (Overnight)",
            is_peak=False,
            is_overnight=True,
            grid_charging_permitted=False,
        )

    # 8:00 AM – 4:00 PM daytime recharge window
    if is_summer:
        return TouPeriod(
            name="Off-Peak",
            season=season,
            window_text="8:00 AM – 4:00 PM (Daytime)",
            is_peak=False,
            is_overnight=False,
            grid_charging_permitted=True,
        )

    return TouPeriod(
        name="Super Off-Peak",
        season=season,
        window_text="8:00 AM – 4:00 PM",
        is_peak=False,
        is_overnight=False,
        grid_charging_permitted=True,
    )


def _resolve_weather_config() -> tuple[float, float, str, str]:
    """Read weather coordinates and timezone from environment variables with safe defaults."""
    try:
        lat = float(os.getenv("WEATHER_LAT", "").strip() or DEFAULT_WEATHER_LAT)
    except ValueError:
        lat = DEFAULT_WEATHER_LAT
    try:
        lon = float(os.getenv("WEATHER_LON", "").strip() or DEFAULT_WEATHER_LON)
    except ValueError:
        lon = DEFAULT_WEATHER_LON
    tz = os.getenv("WEATHER_TIMEZONE", "").strip() or DEFAULT_WEATHER_TZ
    location_name = os.getenv("WEATHER_LOCATION_NAME", "").strip() or DEFAULT_WEATHER_LOCATION
    return lat, lon, tz, location_name


def build_simulated_weather(
    cloud_cover_pct: float,
    label: str = "Simulated",
    current_hour: int | None = None,
    location_name: str | None = None,
) -> WeatherForecast:
    """Create a synthetic weather forecast for testing sunny vs. cloudy days."""
    cc = max(0.0, min(100.0, float(cloud_cover_pct)))
    tx = cloud_cover_to_transmission(cc)
    hr = current_hour if current_hour is not None else datetime.now().hour
    _, _, _, env_location = _resolve_weather_config()

    hourly_cc = {h: cc for h in range(24)}
    hourly_tx = {h: tx for h in range(24)}
    hourly_ghi = {
        h: round(CLEAR_SKY_GHI_WM2[h] * tx, 1) for h in range(24)
    }

    return WeatherForecast(
        cloud_cover_pct=cc,
        shortwave_radiation_wm2=hourly_ghi.get(hr, 0.0),
        solar_transmission=tx,
        hourly_cloud_cover=hourly_cc,
        hourly_shortwave_wm2=hourly_ghi,
        hourly_transmission=hourly_tx,
        source=f"{label} ({cc:.0f}% cloud cover)",
        fetched_at=datetime.now().strftime("%I:%M:%S %p"),
        location_name=location_name or env_location,
    )


def fetch_weather_forecast(
    latitude: float | None = None,
    longitude: float | None = None,
    timezone: str | None = None,
    location_name: str | None = None,
    timeout: int = 8,
) -> WeatherForecast:
    """Fetch live cloud cover and shortwave radiation via Open-Meteo."""
    env_lat, env_lon, env_tz, env_loc = _resolve_weather_config()
    lat = latitude if latitude is not None else env_lat
    lon = longitude if longitude is not None else env_lon
    tz = timezone or env_tz
    loc = location_name or env_loc

    params = {
        "latitude": lat,
        "longitude": lon,
        "current": "cloud_cover,shortwave_radiation",
        "hourly": "cloud_cover,shortwave_radiation",
        "timezone": tz,
        "forecast_days": 1,
    }
    try:
        resp = requests.get(OPEN_METEO_URL, params=params, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()

        current = payload.get("current", {})
        hourly = payload.get("hourly", {})
        times = hourly.get("time", [])
        cc_list = hourly.get("cloud_cover", [])
        ghi_list = hourly.get("shortwave_radiation", [])

        hourly_cc: dict[int, float] = {}
        hourly_ghi: dict[int, float] = {}
        hourly_tx: dict[int, float] = {}

        for idx, iso_ts in enumerate(times[:24]):
            try:
                hr = datetime.fromisoformat(iso_ts).hour
            except ValueError:
                hr = idx % 24
            cc_val = float(cc_list[idx]) if idx < len(cc_list) and cc_list[idx] is not None else 15.0
            ghi_val = float(ghi_list[idx]) if idx < len(ghi_list) and ghi_list[idx] is not None else 0.0
            hourly_cc[hr] = cc_val
            hourly_ghi[hr] = ghi_val
            hourly_tx[hr] = cloud_cover_to_transmission(cc_val)

        for hr in range(24):
            hourly_cc.setdefault(hr, 15.0)
            hourly_tx.setdefault(hr, cloud_cover_to_transmission(hourly_cc[hr]))
            hourly_ghi.setdefault(hr, round(CLEAR_SKY_GHI_WM2[hr] * hourly_tx[hr], 1))

        now_hr = datetime.now().hour
        cur_cc = float(current.get("cloud_cover", hourly_cc[now_hr]))
        cur_ghi = float(current.get("shortwave_radiation", hourly_ghi[now_hr]))
        cur_tx = cloud_cover_to_transmission(cur_cc)

        return WeatherForecast(
            cloud_cover_pct=cur_cc,
            shortwave_radiation_wm2=cur_ghi,
            solar_transmission=cur_tx,
            hourly_cloud_cover=hourly_cc,
            hourly_shortwave_wm2=hourly_ghi,
            hourly_transmission=hourly_tx,
            source=f"Open-Meteo Live ({loc})",
            fetched_at=datetime.now().strftime("%I:%M:%S %p"),
            location_name=loc,
        )
    except Exception as exc:
        return build_simulated_weather(
            cloud_cover_pct=15.0,
            label=f"Fallback — Open-Meteo unavailable ({type(exc).__name__})",
            location_name=loc,
        )


def round_charge_watts(watts: float, max_charge_w: float, step_w: float = CHARGE_STEP_W) -> float:
    """Clamp watts to [0, max_charge_w] and snap positive values to clean step increments."""
    clamped = max(0.0, min(max_charge_w, watts))
    if clamped <= 0.0:
        return 0.0
    snapped = round(clamped / step_w) * step_w
    return max(0.0, min(max_charge_w, snapped))


def project_remaining_dc_solar_kwh(
    current_dt: datetime,
    end_time: time,
    live_dc_solar_w: float,
    weather: WeatherForecast,
    rated_solar_w: float = ECOFLOW_DC_SOLAR_RATED_W,
) -> float:
    """Integrate projected EcoFlow DC solar (kWh) in 15-min steps from current_dt to end_time.

    Uses live DC solar input anchored to the clear-sky solar geometry and scales
    each upcoming 15-minute slot by the hourly Open-Meteo cloud cover transmission factor.
    """
    end_dt = datetime.combine(current_dt.date(), end_time)
    if current_dt >= end_dt:
        return 0.0

    cur_hr = current_dt.hour
    cur_frac = CLEAR_SKY_FRACTION.get(cur_hr, 0.0)
    cur_tx = weather.hourly_transmission.get(cur_hr, weather.solar_transmission)

    # Infer effective clear-sky peak capacity from live DC solar when sun is up
    if live_dc_solar_w > 0 and cur_frac * cur_tx >= 0.10:
        inferred_peak_w = live_dc_solar_w / (cur_frac * cur_tx)
        effective_peak_w = max(0.25 * rated_solar_w, min(1.15 * rated_solar_w, inferred_peak_w))
    else:
        effective_peak_w = rated_solar_w

    total_wh = 0.0
    cursor = current_dt
    step = timedelta(minutes=INTERVAL_MINUTES)

    first_slot = True
    while cursor < end_dt:
        next_cursor = min(end_dt, cursor + step)
        slot_hours = (next_cursor - cursor).total_seconds() / 3600.0
        hr = cursor.hour

        if first_slot and live_dc_solar_w > 0:
            slot_w = min(rated_solar_w * 1.1, live_dc_solar_w)
            first_slot = False
        else:
            frac = CLEAR_SKY_FRACTION.get(hr, 0.0)
            tx = weather.hourly_transmission.get(hr, weather.solar_transmission)
            slot_w = min(rated_solar_w * 1.1, effective_peak_w * frac * tx)

        total_wh += slot_w * slot_hours
        cursor = next_cursor

    return round(total_wh / 1000.0, 2)


def calculate_tou_charge_plan(
    current_soc_pct: float,
    live_dc_solar_w: float,
    weather: WeatherForecast,
    usable_capacity_kwh: float = DEFAULT_USABLE_CAPACITY_KWH,
    target_soc_pct: float = DEFAULT_TARGET_SOC,
    backup_reserve_pct: float = DEFAULT_BACKUP_RESERVE_SOC,
    max_grid_charge_w: float = DEFAULT_MAX_GRID_CHARGE_W,
    recharge_start: time = DEFAULT_RECHARGE_START,
    recharge_end: time = DEFAULT_RECHARGE_END,
    current_dt: datetime | None = None,
) -> ChargePlanResult:
    """Compute the 15-minute TOU-D-PRIME solar-first AC grid charge rate target (W).

    Never allows grid charging during Peak (4:00 PM–9:00 PM) or Overnight (9:00 PM–8:00 AM).
    """
    now_dt = current_dt or datetime.now()
    tou = get_tou_d_prime_period(now_dt)
    now_t = now_dt.time()

    # Enforce hard daytime grid-charging bounds (8:00 AM – 4:00 PM)
    eff_start = max(DAYTIME_START, recharge_start)
    eff_end = min(PEAK_START, recharge_end)
    if eff_end <= eff_start:
        eff_end = PEAK_START

    in_window = eff_start <= now_t < eff_end
    soc_deficit_pct = max(0.0, target_soc_pct - current_soc_pct)
    remaining_kwh_needed = round((soc_deficit_pct / 100.0) * usable_capacity_kwh, 2)

    # Always project remaining DC solar until 4:00 PM if before 4:00 PM
    projected_solar_kwh = project_remaining_dc_solar_kwh(
        current_dt=now_dt,
        end_time=eff_end,
        live_dc_solar_w=max(0.0, live_dc_solar_w),
        weather=weather,
    )

    end_dt = datetime.combine(now_dt.date(), eff_end)
    remaining_hours = (
        max(INTERVAL_MINUTES / 60.0, (end_dt - now_dt).total_seconds() / 3600.0)
        if now_dt < end_dt
        else 0.0
    )

    projected_solar_only_soc = min(
        100.0,
        current_soc_pct + (projected_solar_kwh / usable_capacity_kwh) * 100.0,
    )

    # Hard block during Peak (4–9 PM) and Overnight (9 PM–8 AM)
    if tou.is_peak:
        usable_evening = max(0.0, ((current_soc_pct - backup_reserve_pct) / 100.0) * usable_capacity_kwh)
        return ChargePlanResult(
            tou_period=tou,
            target_grid_charge_w=0.0,
            live_dc_solar_w=live_dc_solar_w,
            remaining_kwh_needed=remaining_kwh_needed,
            projected_remaining_solar_kwh=0.0,
            net_grid_kwh_needed=0.0,
            remaining_window_hours=0.0,
            projected_4pm_soc_pct=round(current_soc_pct, 1),
            projected_4pm_soc_solar_only_pct=round(current_soc_pct, 1),
            usable_evening_kwh=round(usable_evening, 2),
            in_recharge_window=False,
            grid_blocked_reason="SCE Peak (4:00 PM–9:00 PM)",
            inverter_clamped=False,
            interval_minutes=INTERVAL_MINUTES,
            reason=(
                "Peak TOU-D-PRIME hours (4:00 PM–9:00 PM) — AC grid charging locked at 0 W. "
                "Running house on battery so your separate solar array exports at peak NEM credit."
            ),
        )

    if tou.is_overnight:
        usable_evening = max(0.0, ((current_soc_pct - backup_reserve_pct) / 100.0) * usable_capacity_kwh)
        return ChargePlanResult(
            tou_period=tou,
            target_grid_charge_w=0.0,
            live_dc_solar_w=live_dc_solar_w,
            remaining_kwh_needed=remaining_kwh_needed,
            projected_remaining_solar_kwh=0.0,
            net_grid_kwh_needed=0.0,
            remaining_window_hours=0.0,
            projected_4pm_soc_pct=round(current_soc_pct, 1),
            projected_4pm_soc_solar_only_pct=round(current_soc_pct, 1),
            usable_evening_kwh=round(usable_evening, 2),
            in_recharge_window=False,
            grid_blocked_reason="Overnight (9:00 PM–8:00 AM)",
            inverter_clamped=False,
            interval_minutes=INTERVAL_MINUTES,
            reason=(
                "Overnight hours (9:00 PM–8:00 AM) — AC grid charging locked at 0 W. "
                f"Waiting for daytime recharge window ({eff_start.strftime('%I:%M %p').lstrip('0')}–"
                f"{eff_end.strftime('%I:%M %p').lstrip('0')})."
            ),
        )

    if not in_window:
        # Daytime before configured recharge_start (e.g., 8:30 AM when window starts at 10:00 AM)
        usable_evening = max(
            0.0, ((projected_solar_only_soc - backup_reserve_pct) / 100.0) * usable_capacity_kwh
        )
        return ChargePlanResult(
            tou_period=tou,
            target_grid_charge_w=0.0,
            live_dc_solar_w=live_dc_solar_w,
            remaining_kwh_needed=remaining_kwh_needed,
            projected_remaining_solar_kwh=projected_solar_kwh,
            net_grid_kwh_needed=round(max(0.0, remaining_kwh_needed - projected_solar_kwh), 2),
            remaining_window_hours=round(remaining_hours, 2),
            projected_4pm_soc_pct=round(min(target_soc_pct, projected_solar_only_soc), 1),
            projected_4pm_soc_solar_only_pct=round(projected_solar_only_soc, 1),
            usable_evening_kwh=round(usable_evening, 2),
            in_recharge_window=False,
            grid_blocked_reason=(
                f"Before configured start ({eff_start.strftime('%I:%M %p').lstrip('0')})"
            ),
            inverter_clamped=False,
            interval_minutes=INTERVAL_MINUTES,
            reason=(
                f"DC solar charging only until configured recharge window opens at "
                f"{eff_start.strftime('%I:%M %p').lstrip('0')}."
            ),
        )

    # Inside active daytime recharge window (8:00 AM–4:00 PM / configured sub-window)
    net_grid_kwh_needed = max(0.0, remaining_kwh_needed - projected_solar_kwh)

    if remaining_kwh_needed <= 0.0:
        target_w = 0.0
        clamped = False
        projected_4pm_soc = min(100.0, current_soc_pct)
        reason = f"Battery already at {current_soc_pct:.0f}% (≥ {target_soc_pct:.0f}% target) — no grid charge needed."
    elif net_grid_kwh_needed <= 0.0:
        target_w = 0.0
        clamped = False
        projected_4pm_soc = min(100.0, projected_solar_only_soc)
        reason = (
            f"Projected DC solar ({projected_solar_kwh:.2f} kWh) covers remaining "
            f"{remaining_kwh_needed:.2f} kWh needed — 0 W AC grid charge required!"
        )
    else:
        raw_grid_w = (net_grid_kwh_needed * 1000.0) / remaining_hours
        clamped = raw_grid_w > max_grid_charge_w
        target_w = round_charge_watts(raw_grid_w, max_grid_charge_w)
        planned_grid_kwh = (target_w * remaining_hours) / 1000.0
        projected_4pm_soc = min(
            target_soc_pct,
            current_soc_pct + ((projected_solar_kwh + planned_grid_kwh) / usable_capacity_kwh) * 100.0,
        )
        if clamped:
            reason = (
                f"Need {net_grid_kwh_needed:.2f} kWh from grid over {remaining_hours:.1f} hrs "
                f"({raw_grid_w:,.0f} W) — capped at {max_grid_charge_w:,.0f} W inverter limit."
            )
        else:
            reason = (
                f"Need {remaining_kwh_needed:.2f} kWh to hit {target_soc_pct:.0f}% by "
                f"{eff_end.strftime('%I:%M %p').lstrip('0')}; after {projected_solar_kwh:.2f} kWh "
                f"projected DC solar, set AC grid charge to {target_w:,.0f} W."
            )

    usable_evening = max(
        0.0, ((projected_4pm_soc - backup_reserve_pct) / 100.0) * usable_capacity_kwh
    )

    return ChargePlanResult(
        tou_period=tou,
        target_grid_charge_w=target_w,
        live_dc_solar_w=live_dc_solar_w,
        remaining_kwh_needed=remaining_kwh_needed,
        projected_remaining_solar_kwh=projected_solar_kwh,
        net_grid_kwh_needed=round(net_grid_kwh_needed, 2),
        remaining_window_hours=round(remaining_hours, 2),
        projected_4pm_soc_pct=round(projected_4pm_soc, 1),
        projected_4pm_soc_solar_only_pct=round(projected_solar_only_soc, 1),
        usable_evening_kwh=round(usable_evening, 2),
        in_recharge_window=True,
        grid_blocked_reason=None,
        inverter_clamped=clamped,
        interval_minutes=INTERVAL_MINUTES,
        reason=reason,
    )


def build_recharge_trajectory(
    current_dt: datetime,
    current_soc_pct: float,
    live_dc_solar_w: float,
    plan: ChargePlanResult,
    weather: WeatherForecast,
    usable_capacity_kwh: float = DEFAULT_USABLE_CAPACITY_KWH,
    target_soc_pct: float = DEFAULT_TARGET_SOC,
    recharge_end: time = DEFAULT_RECHARGE_END,
) -> list[dict[str, Any]]:
    """Build a 15-minute SOC trajectory from current_dt to recharge_end (4:00 PM).

    Compares projected SOC with the recommended AC grid charge vs. DC solar only.
    """
    eff_end = min(PEAK_START, recharge_end)
    end_dt = datetime.combine(current_dt.date(), eff_end)
    if current_dt >= end_dt:
        return []

    cur_hr = current_dt.hour
    cur_frac = CLEAR_SKY_FRACTION.get(cur_hr, 0.0)
    cur_tx = weather.hourly_transmission.get(cur_hr, weather.solar_transmission)
    if live_dc_solar_w > 0 and cur_frac * cur_tx >= 0.10:
        effective_peak_w = max(
            0.25 * ECOFLOW_DC_SOLAR_RATED_W,
            min(1.15 * ECOFLOW_DC_SOLAR_RATED_W, live_dc_solar_w / (cur_frac * cur_tx)),
        )
    else:
        effective_peak_w = ECOFLOW_DC_SOLAR_RATED_W

    rows: list[dict[str, Any]] = []
    soc_plan = current_soc_pct
    soc_solar_only = current_soc_pct
    cursor = current_dt
    step = timedelta(minutes=INTERVAL_MINUTES)
    first_slot = True

    while True:
        rows.append(
            {
                "time_label": cursor.strftime("%I:%M %p").lstrip("0"),
                "timestamp": cursor,
                "soc_with_plan_pct": round(soc_plan, 1),
                "soc_solar_only_pct": round(soc_solar_only, 1),
                "target_soc_pct": target_soc_pct,
            }
        )
        if cursor >= end_dt:
            break

        next_cursor = min(end_dt, cursor + step)
        slot_hours = (next_cursor - cursor).total_seconds() / 3600.0
        hr = cursor.hour

        if first_slot and live_dc_solar_w > 0:
            slot_solar_w = min(ECOFLOW_DC_SOLAR_RATED_W * 1.1, live_dc_solar_w)
            first_slot = False
        else:
            frac = CLEAR_SKY_FRACTION.get(hr, 0.0)
            tx = weather.hourly_transmission.get(hr, weather.solar_transmission)
            slot_solar_w = min(ECOFLOW_DC_SOLAR_RATED_W * 1.1, effective_peak_w * frac * tx)

        solar_kwh = (slot_solar_w * slot_hours) / 1000.0
        grid_kwh = (plan.target_grid_charge_w * slot_hours) / 1000.0 if plan.in_recharge_window else 0.0

        soc_solar_only = min(100.0, soc_solar_only + (solar_kwh / usable_capacity_kwh) * 100.0)
        soc_plan = min(
            max(target_soc_pct, soc_solar_only),
            soc_plan + ((solar_kwh + grid_kwh) / usable_capacity_kwh) * 100.0,
        )
        cursor = next_cursor

    return rows
