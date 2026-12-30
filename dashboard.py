"""Streamlit web dashboard for EcoFlow SHP2 + 3x DELTA Pro Ultra on SCE NEM TOU-D-PRIME."""

from __future__ import annotations

import os
from datetime import datetime, time, timedelta
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from test_connection import (
    DEFAULT_API_HOST,
    EcoFlowClient,
    MockEcoFlowClient,
    extract_dpu_metrics,
    extract_shp2_metrics,
    is_dpu_device,
    is_shp2_device,
)
from tou_solar_optimizer import (
    DEFAULT_BACKUP_RESERVE_SOC,
    DEFAULT_MAX_GRID_CHARGE_W,
    DEFAULT_RECHARGE_END,
    DEFAULT_RECHARGE_START,
    DEFAULT_TARGET_SOC,
    DEFAULT_USABLE_CAPACITY_KWH,
    INTERVAL_MINUTES,
    TouPeriod,
    WeatherForecast,
    build_recharge_trajectory,
    build_simulated_weather,
    calculate_tou_charge_plan,
    fetch_weather_forecast,
    get_tou_d_prime_period,
)

load_dotenv()

st.set_page_config(
    page_title="EcoFlow TOU-D-PRIME Dashboard",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

CUSTOM_CSS = """
<style>
div[data-testid="stMetric"] {
    background-color: rgba(128, 128, 128, 0.08);
    border: 1px solid rgba(128, 128, 128, 0.2);
    border-radius: 0.75rem;
    padding: 0.75rem 0.9rem;
}
div[data-testid="stMetricValue"] {
    font-size: clamp(1.2rem, 1.75vw, 1.8rem) !important;
    overflow: visible !important;
    text-overflow: clip !important;
}
div[data-testid="stMetricValue"] > div {
    overflow: visible !important;
    text-overflow: clip !important;
    white-space: nowrap !important;
}
.mini-metric-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.6rem;
    margin-top: 0.5rem;
    margin-bottom: 0.5rem;
}
.mini-metric-card {
    background-color: rgba(128, 128, 128, 0.08);
    border: 1px solid rgba(128, 128, 128, 0.2);
    border-radius: 0.65rem;
    padding: 0.65rem 0.75rem;
}
.mini-metric-label {
    font-size: 0.8rem;
    opacity: 0.78;
    margin-bottom: 0.2rem;
}
.mini-metric-value {
    font-size: 1.25rem;
    font-weight: 700;
    line-height: 1.2;
    white-space: nowrap;
}
.status-pill {
    display: inline-block;
    padding: 0.15rem 0.6rem;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
}
.status-online {
    background-color: rgba(34, 197, 94, 0.16);
    color: #22c55e;
}
.status-offline {
    background-color: rgba(239, 68, 68, 0.16);
    color: #ef4444;
}
.tou-badge {
    display: inline-block;
    padding: 0.35rem 0.85rem;
    border-radius: 999px;
    font-size: 0.88rem;
    font-weight: 700;
    letter-spacing: 0.01em;
}
.tou-super-off-peak {
    background-color: rgba(16, 185, 129, 0.18);
    color: #10b981;
    border: 1px solid rgba(16, 185, 129, 0.45);
}
.tou-off-peak {
    background-color: rgba(59, 130, 246, 0.18);
    color: #3b82f6;
    border: 1px solid rgba(59, 130, 246, 0.45);
}
.tou-peak {
    background-color: rgba(239, 68, 68, 0.18);
    color: #ef4444;
    border: 1px solid rgba(239, 68, 68, 0.45);
}
.hero-card {
    background: linear-gradient(135deg, rgba(16, 185, 129, 0.10), rgba(59, 130, 246, 0.10));
    border: 1px solid rgba(16, 185, 129, 0.35);
    border-radius: 0.75rem;
    padding: 1.15rem 1.35rem;
    text-align: center;
}
.hero-card-blocked {
    background: linear-gradient(135deg, rgba(239, 68, 68, 0.10), rgba(245, 158, 11, 0.10));
    border: 1px solid rgba(239, 68, 68, 0.35);
    border-radius: 0.75rem;
    padding: 1.15rem 1.35rem;
    text-align: center;
}
.hero-label {
    font-size: 0.88rem;
    opacity: 0.85;
    margin-bottom: 0.2rem;
}
.hero-value {
    font-size: 2.2rem;
    font-weight: 700;
    line-height: 1.15;
}
.hero-sub {
    font-size: 0.84rem;
    opacity: 0.82;
    margin-top: 0.35rem;
}
</style>
"""

MOCK_WEATHER_PRESETS: dict[str, float | None] = {
    "Sunny (10% clouds)": 10.0,
    "Partly Cloudy (55% clouds)": 55.0,
    "Cloudy / Overcast (90% clouds)": 90.0,
    "Live Open-Meteo Forecast": None,
}


def fetch_system_telemetry(mock_mode: bool, mock_solar_scale: float = 1.0) -> dict[str, Any]:
    """Fetch telemetry from MockEcoFlowClient or live EcoFlow Open API."""
    configured_shp2_sn = os.getenv("ECOFLOW_SHP2_SN", "").strip()
    api_host = os.getenv("ECOFLOW_API_HOST", DEFAULT_API_HOST).strip() or DEFAULT_API_HOST
    warnings: list[str] = []

    if mock_mode:
        client: EcoFlowClient | MockEcoFlowClient = MockEcoFlowClient(
            shp2_sn=configured_shp2_sn or "Y711ZAB4ZE6M0001"
        )
    else:
        access_key = os.getenv("ECOFLOW_ACCESS_KEY", "").strip()
        secret_key = os.getenv("ECOFLOW_SECRET_KEY", "").strip()
        missing = [
            name
            for name, val in (
                ("ECOFLOW_ACCESS_KEY", access_key),
                ("ECOFLOW_SECRET_KEY", secret_key),
            )
            if not val or val.startswith("your_")
        ]
        if missing:
            raise ValueError(
                f"Missing or placeholder credentials in .env: {', '.join(missing)}. "
                "Add your EcoFlow keys to .env or enable Mock Mode in the sidebar."
            )
        client = EcoFlowClient(
            access_key=access_key,
            secret_key=secret_key,
            base_url=api_host,
        )

    devices = client.get_device_list()
    shp2_device = next((d for d in devices if is_shp2_device(d, configured_shp2_sn)), None)
    shp2_sn = configured_shp2_sn or (shp2_device["sn"] if shp2_device else "")
    dpu_devices = [d for d in devices if is_dpu_device(d) and d.get("sn") != shp2_sn]

    shp2_metrics: dict[str, float | None] = {
        "battery_pct": None,
        "grid_w": None,
        "home_load_w": None,
    }
    shp2_raw: dict[str, Any] = {}
    if shp2_sn:
        try:
            shp2_raw = client.get_device_quota_all(shp2_sn)
            shp2_metrics = extract_shp2_metrics(shp2_raw)
        except Exception as exc:
            warnings.append(f"Failed to fetch Smart Home Panel 2 quota ({shp2_sn}): {exc}")
    else:
        warnings.append("Smart Home Panel 2 not found. Set ECOFLOW_SHP2_SN in .env.")

    dpu_units: list[dict[str, Any]] = []
    for dev in dpu_devices:
        sn = dev.get("sn", "")
        raw: dict[str, Any] = {}
        metrics: dict[str, float | None] = {
            "soc": None,
            "lv_solar_w": None,
            "hv_solar_w": None,
            "solar_w": None,
        }
        try:
            raw = client.get_device_quota_all(sn)
            metrics = extract_dpu_metrics(raw)
        except Exception as exc:
            warnings.append(f"Failed to fetch DELTA Pro Ultra quota ({sn}): {exc}")

        lv_w = metrics["lv_solar_w"]
        hv_w = metrics["hv_solar_w"]
        sol_w = metrics["solar_w"]
        if mock_mode:
            lv_w = round(lv_w * mock_solar_scale, 0) if lv_w is not None else None
            hv_w = round(hv_w * mock_solar_scale, 0) if hv_w is not None else None
            sol_w = (lv_w or 0.0) + (hv_w or 0.0) if (lv_w is not None or hv_w is not None) else None

        dpu_units.append(
            {
                "name": dev.get("deviceName") or dev.get("productName") or sn,
                "sn": sn,
                "online": dev.get("online") == 1,
                "soc": metrics["soc"],
                "lv_solar_w": lv_w,
                "hv_solar_w": hv_w,
                "solar_w": sol_w,
                "raw": raw,
            }
        )

    solar_vals = [u["solar_w"] for u in dpu_units if u["solar_w"] is not None]
    total_solar_w = sum(solar_vals) if solar_vals else None

    overall_battery_pct = shp2_metrics["battery_pct"]
    if overall_battery_pct is None:
        soc_vals = [u["soc"] for u in dpu_units if u["soc"] is not None]
        if soc_vals:
            overall_battery_pct = sum(soc_vals) / len(soc_vals)

    return {
        "mode": "Mock Mode" if mock_mode else "Live Mode",
        "api_host": api_host,
        "fetched_at": datetime.now().strftime("%I:%M:%S %p"),
        "shp2_sn": shp2_sn,
        "shp2_online": bool(shp2_device and shp2_device.get("online") == 1),
        "overall_battery_pct": overall_battery_pct,
        "total_solar_w": total_solar_w,
        "grid_draw_w": shp2_metrics["grid_w"],
        "home_load_w": shp2_metrics["home_load_w"],
        "dpu_units": dpu_units,
        "warnings": warnings,
        "raw": {
            "devices": devices,
            "shp2": shp2_raw,
            "dpu": {u["sn"]: u["raw"] for u in dpu_units},
        },
    }


@st.cache_data(ttl=INTERVAL_MINUTES * 60, show_spinner=False)
def get_cached_weather_forecast() -> WeatherForecast:
    """Cache live Open-Meteo cloud cover on the 15-minute optimizer cadence."""
    return fetch_weather_forecast()


def fmt_watts(val: float | None) -> str:
    return f"{val:,.0f} W" if val is not None else "N/A"


def fmt_pct(val: float | None) -> str:
    return f"{val:.0f}%" if val is not None else "N/A"


def _nearest_15min_time(dt: datetime) -> time:
    total_mins = dt.hour * 60 + (dt.minute // 15) * 15
    return time(total_mins // 60, total_mins % 60)


def render_tou_badge_html(tou: TouPeriod) -> str:
    if tou.is_peak:
        css_cls = "tou-peak"
        icon = "🔴"
    elif tou.name == "Super Off-Peak":
        css_cls = "tou-super-off-peak"
        icon = "🟢"
    else:
        css_cls = "tou-off-peak"
        icon = "🔵"
    return (
        f"<span class='tou-badge {css_cls}'>"
        f"{icon} SCE TOU-D-PRIME: {tou.name} · {tou.window_text} ({tou.season})"
        f"</span>"
    )


def build_soc_trajectory_chart(
    rows: list[dict[str, Any]],
    target_soc_pct: float,
    backup_reserve_pct: float,
) -> alt.LayerChart:
    """Build a 15-minute Altair trajectory chart to 4:00 PM (TOU Plan vs. DC Solar Only)."""
    df = pd.DataFrame(rows)
    melted = df.melt(
        id_vars=["time_label", "timestamp"],
        value_vars=["soc_with_plan_pct", "soc_solar_only_pct"],
        var_name="series",
        value_name="soc_pct",
    )
    melted["Trajectory"] = melted["series"].map(
        {
            "soc_with_plan_pct": "With TOU Solar + Grid Plan (%)",
            "soc_solar_only_pct": "DC Solar Only (%)",
        }
    )
    order = df["time_label"].tolist()

    lines = (
        alt.Chart(melted)
        .mark_line(point=True, strokeWidth=2.5)
        .encode(
            x=alt.X("time_label:N", sort=order, title="Time (15-min intervals to 4:00 PM)"),
            y=alt.Y("soc_pct:Q", title="Battery SOC (%)", scale=alt.Scale(domain=[0, 100])),
            color=alt.Color(
                "Trajectory:N",
                scale=alt.Scale(
                    domain=[
                        "With TOU Solar + Grid Plan (%)",
                        "DC Solar Only (%)",
                    ],
                    range=["#10b981", "#f59e0b"],
                ),
                legend=alt.Legend(orient="top", title=None),
            ),
            tooltip=[
                alt.Tooltip("time_label:N", title="Time"),
                alt.Tooltip("Trajectory:N", title="Mode"),
                alt.Tooltip("soc_pct:Q", title="Projected SOC (%)", format=".1f"),
            ],
        )
    )

    ref_df = pd.DataFrame(
        [
            {"label": f"Target SOC ({target_soc_pct:.0f}%)", "y": target_soc_pct, "color": "#10b981"},
            {"label": f"Backup Reserve ({backup_reserve_pct:.0f}%)", "y": backup_reserve_pct, "color": "#ef4444"},
        ]
    )
    ref_rules = (
        alt.Chart(ref_df)
        .mark_rule(strokeDash=[5, 5], strokeWidth=1.5)
        .encode(
            y="y:Q",
            color=alt.Color("color:N", scale=None),
            tooltip=[alt.Tooltip("label:N", title="Threshold")],
        )
    )

    return (lines + ref_rules).properties(
        height=300,
        title="Projected Battery SOC Trajectory to 4:00 PM",
    )


def main() -> None:
    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

    # --- Sidebar ---
    with st.sidebar:
        st.title("⚡ EcoFlow Controls")
        mock_mode = st.toggle(
            "Mock Mode",
            value=True,
            help="Switch between sample telemetry (test sunny vs. cloudy days) and live EcoFlow Open API.",
        )

        if mock_mode:
            st.info("Running in **Mock Mode** — test sunny vs. cloudy weather below.")
            weather_preset = st.selectbox(
                "Mock Weather Condition",
                options=list(MOCK_WEATHER_PRESETS.keys()),
                index=0,
                help="Compare how sunny vs. cloudy skies change projected DC solar and AC grid charging.",
            )
            sim_time = st.slider(
                "Simulated Time of Day",
                min_value=time(0, 0),
                max_value=time(23, 45),
                value=_nearest_15min_time(datetime.now()),
                step=timedelta(minutes=15),
                format="h:mm A",
                help="Slide across 8 AM–4 PM (Super Off-Peak), 4–9 PM (Peak), and 9 PM–8 AM (Overnight).",
            )
            sim_soc_override = st.slider(
                "Mock Starting SOC (%)",
                min_value=20,
                max_value=100,
                value=62,
                step=1,
                format="%d%%",
                help="Adjust mock battery SOC to test sunny vs. cloudy recharge rates.",
            )
        else:
            st.success("Running in **Live Mode** via EcoFlow Open API.")
            weather_preset = "Live Open-Meteo Forecast"
            sim_time = datetime.now().time()
            sim_soc_override = None

        st.divider()
        st.subheader("System Parameters")
        usable_capacity_kwh = st.number_input(
            "Usable Battery Capacity (kWh)",
            min_value=6.0,
            max_value=95.0,
            value=DEFAULT_USABLE_CAPACITY_KWH,
            step=0.1,
            format="%.1f",
            help="Total usable battery capacity across your 3 DELTA Pro Ultra inverters (default 55.3 kWh).",
        )
        max_grid_charge_w = st.number_input(
            "Max AC Grid Charge Rate (W)",
            min_value=500,
            max_value=14400,
            value=int(DEFAULT_MAX_GRID_CHARGE_W),
            step=300,
            help="Maximum AC grid charging power through Smart Home Panel 2.",
        )

        st.divider()
        if st.button("🔄 Refresh Telemetry", width="stretch"):
            st.rerun()
        show_raw = st.checkbox("Show Raw API JSON", value=False)

    # --- Resolve Weather & Simulated Datetime ---
    current_dt = datetime.combine(datetime.today().date(), sim_time)
    preset_cc = MOCK_WEATHER_PRESETS.get(weather_preset)
    if preset_cc is not None:
        weather = build_simulated_weather(
            cloud_cover_pct=preset_cc,
            label=weather_preset.split(" (")[0],
            current_hour=current_dt.hour,
        )
        mock_solar_scale = weather.solar_transmission
    else:
        weather = get_cached_weather_forecast()
        mock_solar_scale = weather.hourly_transmission.get(current_dt.hour, weather.solar_transmission)

    # --- Fetch Telemetry ---
    try:
        data = fetch_system_telemetry(mock_mode=mock_mode, mock_solar_scale=mock_solar_scale)
    except Exception as exc:
        st.error(f"Unable to load EcoFlow telemetry: {exc}")
        st.stop()

    overall_soc = float(sim_soc_override) if (mock_mode and sim_soc_override is not None) else data["overall_battery_pct"]
    total_solar = data["total_solar_w"]
    grid_draw = data["grid_draw_w"]
    home_load = data["home_load_w"]

    # --- Header + SCE TOU-D-PRIME Period Badge ---
    current_tou = get_tou_d_prime_period(current_dt)
    header_col, meta_col = st.columns([4, 1])
    with header_col:
        st.title("EcoFlow SCE TOU-D-PRIME Dashboard")
        st.markdown(render_tou_badge_html(current_tou), unsafe_allow_html=True)
    with meta_col:
        st.markdown(
            f"<div style='text-align:right; padding-top:1.1rem;'>"
            f"<strong>{data['mode']}</strong><br>"
            f"<span style='font-size:0.85rem; opacity:0.75;'>"
            f"{current_dt.strftime('%I:%M %p').lstrip('0')} · Updated {data['fetched_at']}"
            f"</span></div>",
            unsafe_allow_html=True,
        )

    for warning in data["warnings"]:
        st.warning(warning)

    st.write("")

    # --- 1. Top-Level Metric Cards ---
    st.subheader("System Overview")
    m1, m2, m3, m4 = st.columns(4)

    m1.metric(
        label="Overall Battery",
        value=fmt_pct(overall_soc),
        delta=(
            f"{(overall_soc / 100.0) * usable_capacity_kwh:.1f} / {usable_capacity_kwh:.1f} kWh"
            if overall_soc is not None
            else None
        ),
        delta_color="off",
    )
    m2.metric(
        label="EcoFlow DC Solar Input",
        value=fmt_watts(total_solar),
        delta=f"Clouds: {weather.cloud_cover_pct:.0f}% ({weather.solar_transmission:.0%} sky)",
        delta_color="off",
    )
    m3.metric(
        label="Current SHP2 Grid Draw",
        value=fmt_watts(grid_draw),
        delta=current_tou.name,
        delta_color="off",
    )
    m4.metric(
        label="Home Load",
        value=fmt_watts(home_load),
        delta=(
            f"{min(100.0, (total_solar / home_load) * 100.0):.0f}% DC solar covered"
            if (total_solar is not None and home_load and home_load > 0)
            else None
        ),
        delta_color="off",
    )

    st.divider()

    # --- 2. 3-Column DELTA Pro Ultra Breakdown ---
    st.subheader("DELTA Pro Ultra Inverters (55.3 kWh Bank)")
    dpu_units = data["dpu_units"]

    if not dpu_units:
        st.info("No DELTA Pro Ultra inverters detected on this account.")
    else:
        cols = st.columns(3)
        for idx, unit in enumerate(dpu_units):
            with cols[idx % 3]:
                with st.container(border=True):
                    pill_cls = "status-online" if unit["online"] else "status-offline"
                    pill_txt = "ONLINE" if unit["online"] else "OFFLINE"
                    st.markdown(
                        f"<div style='display:flex; justify-content:space-between; align-items:center;'>"
                        f"<span style='font-weight:700; font-size:1.05rem;'>{unit['name']}</span>"
                        f"<span class='status-pill {pill_cls}'>{pill_txt}</span>"
                        f"</div>"
                        f"<div style='font-size:0.8rem; opacity:0.65; margin-bottom:0.6rem;'>SN: {unit['sn']}</div>",
                        unsafe_allow_html=True,
                    )

                    soc_val = unit["soc"]
                    if mock_mode and overall_soc is not None and data["overall_battery_pct"]:
                        # Keep relative pack spread when user moves Mock Starting SOC slider
                        offset = (soc_val or overall_soc) - data["overall_battery_pct"]
                        soc_val = max(0.0, min(100.0, overall_soc + offset))

                    st.metric("Battery %", fmt_pct(soc_val))
                    st.progress(
                        min(100, max(0, int(round(soc_val)))) if soc_val is not None else 0
                    )

                    st.markdown(
                        f"<div class='mini-metric-grid'>"
                        f"<div class='mini-metric-card'>"
                        f"<div class='mini-metric-label'>LV Solar</div>"
                        f"<div class='mini-metric-value'>{fmt_watts(unit['lv_solar_w'])}</div>"
                        f"</div>"
                        f"<div class='mini-metric-card'>"
                        f"<div class='mini-metric-label'>HV Solar</div>"
                        f"<div class='mini-metric-value'>{fmt_watts(unit['hv_solar_w'])}</div>"
                        f"</div>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )
                    st.caption(f"Combined DC Solar: **{fmt_watts(unit['solar_w'])}**")

    st.divider()

    # --- 3. SCE NEM TOU-D-PRIME Solar-First Optimizer ---
    st.subheader("SCE NEM TOU-D-PRIME Solar-First Optimizer")
    with st.container(border=True):
        ctrl_col, readout_col = st.columns([3, 2], gap="large")

        with ctrl_col:
            s1, s2 = st.columns(2)
            with s1:
                target_soc = st.slider(
                    "Target SOC (%)",
                    min_value=50,
                    max_value=100,
                    value=int(DEFAULT_TARGET_SOC),
                    step=1,
                    format="%d%%",
                    help="Target battery state of charge to reach right at 4:00 PM.",
                )
            with s2:
                backup_reserve_soc = st.slider(
                    "Backup Reserve (%)",
                    min_value=5,
                    max_value=50,
                    value=int(DEFAULT_BACKUP_RESERVE_SOC),
                    step=1,
                    format="%d%%",
                    help="Minimum battery reserve held for outages during evening/overnight discharge.",
                )

            recharge_window = st.slider(
                "Daytime Recharge Window (Start – End)",
                min_value=time(8, 0),
                max_value=time(16, 0),
                value=(DEFAULT_RECHARGE_START, DEFAULT_RECHARGE_END),
                step=timedelta(minutes=30),
                format="h:mm A",
                help=(
                    "Default 8:00 AM–4:00 PM (configurable e.g. 10:00 AM–4:00 PM). "
                    "Grid charging is always locked to 0 W during Peak (4–9 PM) and Overnight (9 PM–8 AM)."
                ),
            )

            w1, w2, w3 = st.columns(3)
            w1.metric("Cloud Cover", f"{weather.cloud_cover_pct:.0f}%")
            w2.metric("Solar Irradiance", f"{weather.shortwave_radiation_wm2:,.0f} W/m²")
            w3.metric("Sky Transmission", f"{weather.solar_transmission:.0%}")
            st.caption(f"Weather Source: {weather.source}")

        plan = calculate_tou_charge_plan(
            current_soc_pct=overall_soc if overall_soc is not None else 0.0,
            live_dc_solar_w=total_solar if total_solar is not None else 0.0,
            weather=weather,
            usable_capacity_kwh=float(usable_capacity_kwh),
            target_soc_pct=float(target_soc),
            backup_reserve_pct=float(backup_reserve_soc),
            max_grid_charge_w=float(max_grid_charge_w),
            recharge_start=recharge_window[0],
            recharge_end=recharge_window[1],
            current_dt=current_dt,
        )

        with readout_col:
            card_cls = "hero-card-blocked" if plan.grid_blocked_reason else "hero-card"
            st.markdown(
                f"<div class='{card_cls}'>"
                f"<div class='hero-label'>Target AC Grid Charge Rate ({plan.interval_minutes}-min)</div>"
                f"<div class='hero-value'>{plan.target_grid_charge_w:,.0f} W</div>"
                f"<div class='hero-sub'>{plan.reason}</div>"
                f"</div>",
                unsafe_allow_html=True,
            )

            r1, r2 = st.columns(2)
            r1.metric(
                label="DC Solar vs. Grid Target",
                value=f"{plan.live_dc_solar_w:,.0f} W",
                delta=f"Grid: {plan.target_grid_charge_w:,.0f} W",
                delta_color="off",
            )
            r2.metric(
                label="Projected 4:00 PM SOC",
                value=f"{plan.projected_4pm_soc_pct:.1f}%",
                delta=f"Solar-only: {plan.projected_4pm_soc_solar_only_pct:.1f}%",
                delta_color="off",
            )

        # Formula & Evening Readiness Breakdown
        b1, b2, b3, b4 = st.columns(4)
        b1.metric("Remaining Needed to Target", f"{plan.remaining_kwh_needed:.2f} kWh")
        b2.metric("Projected Remaining DC Solar", f"{plan.projected_remaining_solar_kwh:.2f} kWh")
        b3.metric(
            "Net Grid Energy Needed",
            f"{plan.net_grid_kwh_needed:.2f} kWh",
            delta=f"{plan.remaining_window_hours:.1f} hrs left" if plan.remaining_window_hours > 0 else "Window closed",
            delta_color="off",
        )
        b4.metric(
            "Usable Evening Battery",
            f"{plan.usable_evening_kwh:.1f} kWh",
            delta=f"Above {backup_reserve_soc}% reserve",
            delta_color="off",
        )

        # 15-minute SOC Trajectory Chart (when before 4:00 PM)
        trajectory = build_recharge_trajectory(
            current_dt=current_dt,
            current_soc_pct=overall_soc if overall_soc is not None else 0.0,
            live_dc_solar_w=total_solar if total_solar is not None else 0.0,
            plan=plan,
            weather=weather,
            usable_capacity_kwh=float(usable_capacity_kwh),
            target_soc_pct=float(target_soc),
            recharge_end=recharge_window[1],
        )
        if trajectory:
            chart = build_soc_trajectory_chart(
                trajectory,
                target_soc_pct=float(target_soc),
                backup_reserve_pct=float(backup_reserve_soc),
            )
            st.altair_chart(chart, width="stretch")
        else:
            st.info(
                f"Currently in **{plan.tou_period.name} ({plan.tou_period.window_text})** — "
                f"AC grid charging is locked at **0 W** while your {plan.usable_evening_kwh:.1f} kWh "
                f"of usable battery powers the home above your {backup_reserve_soc}% Backup Reserve."
            )

    if show_raw:
        st.divider()
        st.subheader("Raw Telemetry Payloads")
        st.json(data["raw"])


if __name__ == "__main__":
    main()
