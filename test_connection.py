"""Test connectivity and telemetry retrieval from the EcoFlow Open API.

Supports both live EcoFlow Open API calls (HMAC-SHA256 signed requests) and a
``--mock`` mode with sample Smart Home Panel 2 + 3x DELTA Pro Ultra data.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import random
import sys
import time
from typing import Any

import requests
from dotenv import load_dotenv

DEFAULT_API_HOST = "https://api-a.ecoflow.com"
DEVICE_LIST_PATH = "/iot-open/sign/device/list"
DEVICE_QUOTA_ALL_PATH = "/iot-open/sign/device/quota/all"


def flatten_params(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten nested dicts/lists into EcoFlow Open API signature key/value pairs."""
    flattened: dict[str, str] = {}
    for key, value in data.items():
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if value is None:
            continue
        if isinstance(value, dict):
            flattened.update(flatten_params(value, full_key))
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                item_key = f"{full_key}[{idx}]"
                if isinstance(item, dict):
                    flattened.update(flatten_params(item, item_key))
                elif item is not None:
                    flattened[item_key] = str(item)
        elif isinstance(value, bool):
            flattened[full_key] = "true" if value else "false"
        else:
            flattened[full_key] = str(value)
    return flattened


def generate_signature(
    access_key: str,
    secret_key: str,
    nonce: str,
    timestamp: str,
    params: dict[str, Any] | None = None,
) -> str:
    """Compute the EcoFlow Open API HMAC-SHA256 hex signature.

    EcoFlow's signing rule:
    1. Flatten and ASCII-sort request parameters (if any) as ``k=v`` joined by ``&``.
    2. Append ``accessKey=<key>&nonce=<nonce>&timestamp=<ms>`` in that exact order.
    3. Sign with HMAC-SHA256 using ``secret_key`` and lowercase hex encode.
    """
    parts: list[str] = []
    if params:
        flat = flatten_params(params)
        sorted_pairs = [f"{k}={flat[k]}" for k in sorted(flat.keys())]
        if sorted_pairs:
            parts.append("&".join(sorted_pairs))

    parts.append(f"accessKey={access_key}")
    parts.append(f"nonce={nonce}")
    parts.append(f"timestamp={timestamp}")
    sign_string = "&".join(parts)

    return hmac.new(
        secret_key.encode("utf-8"),
        sign_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def build_signed_headers(
    access_key: str,
    secret_key: str,
    params: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Generate signed EcoFlow Open API request headers."""
    nonce = f"{random.randint(100000, 999999)}"
    timestamp = str(int(time.time() * 1000))
    sign = generate_signature(
        access_key=access_key,
        secret_key=secret_key,
        nonce=nonce,
        timestamp=timestamp,
        params=params,
    )
    return {
        "accessKey": access_key,
        "nonce": nonce,
        "timestamp": timestamp,
        "sign": sign,
    }


class EcoFlowClient:
    """Minimal client for signed EcoFlow Open API GET requests."""

    def __init__(
        self,
        access_key: str,
        secret_key: str,
        base_url: str = DEFAULT_API_HOST,
        timeout: int = 15,
    ) -> None:
        self.access_key = access_key
        self.secret_key = secret_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _signed_get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = build_signed_headers(self.access_key, self.secret_key, params)
        url = f"{self.base_url}{path}"
        response = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()

        code = str(payload.get("code", ""))
        if code != "0":
            message = payload.get("message", "Unknown EcoFlow API error")
            raise RuntimeError(f"EcoFlow API error (code={code}): {message}")
        return payload

    def get_device_list(self) -> list[dict[str, Any]]:
        """Call GET /iot-open/sign/device/list."""
        payload = self._signed_get(DEVICE_LIST_PATH)
        return payload.get("data", [])

    def get_device_quota_all(self, sn: str) -> dict[str, Any]:
        """Call GET /iot-open/sign/device/quota/all for a device serial number."""
        payload = self._signed_get(DEVICE_QUOTA_ALL_PATH, params={"sn": sn})
        return payload.get("data", {})


class MockEcoFlowClient:
    """Returns realistic sample data for a Smart Home Panel 2 + 3x DELTA Pro Ultra."""

    def __init__(self, shp2_sn: str = "Y711ZAB4ZE6M0001") -> None:
        self.shp2_sn = shp2_sn
        self._dpu_sns = [
            "Y711DPU1ZE6M1001",
            "Y711DPU2ZE6M1002",
            "Y711DPU3ZE6M1003",
        ]

    def get_device_list(self) -> list[dict[str, Any]]:
        return [
            {
                "sn": self.shp2_sn,
                "deviceName": "Smart Home Panel 2",
                "productName": "Smart Home Panel 2",
                "online": 1,
            },
            {
                "sn": self._dpu_sns[0],
                "deviceName": "DELTA Pro Ultra 1",
                "productName": "DELTA Pro Ultra",
                "online": 1,
            },
            {
                "sn": self._dpu_sns[1],
                "deviceName": "DELTA Pro Ultra 2",
                "productName": "DELTA Pro Ultra",
                "online": 1,
            },
            {
                "sn": self._dpu_sns[2],
                "deviceName": "DELTA Pro Ultra 3",
                "productName": "DELTA Pro Ultra",
                "online": 1,
            },
        ]

    def get_device_quota_all(self, sn: str) -> dict[str, Any]:
        if sn == self.shp2_sn:
            return {
                "backupIncreInfo.backupBatPer": 78,
                "wattInfo.gridWatt": 420.0,
                "wattInfo.allHallWatt": 2860.0,
                "wattInfo.chWatt": [310.0, 180.0, 950.0, 420.0, 0.0, 1000.0],
                "loadInfo.hall1Watt": 2860.0,
                "gridSta": 1,
            }

        mock_dpu_quotas = {
            self._dpu_sns[0]: {
                "hs_yj751_pd_appshow_addr.soc": 82,
                "hs_yj751_pd_appshow_addr.inLvMpptPwr": 380.0,
                "hs_yj751_pd_appshow_addr.inHvMpptPwr": 1240.0,
                "hs_yj751_pd_appshow_addr.wattsInSum": 1620.0,
                "hs_yj751_pd_appshow_addr.wattsOutSum": 980.0,
            },
            self._dpu_sns[1]: {
                "hs_yj751_pd_appshow_addr.soc": 76,
                "hs_yj751_pd_appshow_addr.inLvMpptPwr": 290.0,
                "hs_yj751_pd_appshow_addr.inHvMpptPwr": 1150.0,
                "hs_yj751_pd_appshow_addr.wattsInSum": 1440.0,
                "hs_yj751_pd_appshow_addr.wattsOutSum": 920.0,
            },
            self._dpu_sns[2]: {
                "hs_yj751_pd_appshow_addr.soc": 75,
                "hs_yj751_pd_appshow_addr.inLvMpptPwr": 310.0,
                "hs_yj751_pd_appshow_addr.inHvMpptPwr": 980.0,
                "hs_yj751_pd_appshow_addr.wattsInSum": 1290.0,
                "hs_yj751_pd_appshow_addr.wattsOutSum": 540.0,
            },
        }
        return mock_dpu_quotas.get(sn, {})


def lookup_quota(quota: dict[str, Any], *candidate_keys: str) -> Any:
    """Look up a quota value by flat dot-delimited key or nested dict path."""
    for key in candidate_keys:
        if key in quota and quota[key] is not None:
            return quota[key]

        if "." in key:
            current: Any = quota
            for part in key.split("."):
                if isinstance(current, dict) and part in current:
                    current = current[part]
                else:
                    current = None
                    break
            if current is not None:
                return current
    return None


def to_float(value: Any) -> float | None:
    """Safely coerce a telemetry value to float."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def extract_dpu_metrics(quota: dict[str, Any]) -> dict[str, float | None]:
    """Extract battery SOC and solar input watts from a DELTA Pro Ultra quota."""
    soc = to_float(
        lookup_quota(
            quota,
            "hs_yj751_pd_appshow_addr.soc",
            "bms_bmsStatus.soc",
            "soc",
        )
    )

    lv_solar = to_float(
        lookup_quota(
            quota,
            "hs_yj751_pd_appshow_addr.inLvMpptPwr",
            "inLvMpptPwr",
            "pv1Watts",
        )
    )
    hv_solar = to_float(
        lookup_quota(
            quota,
            "hs_yj751_pd_appshow_addr.inHvMpptPwr",
            "inHvMpptPwr",
            "pv2Watts",
        )
    )

    if lv_solar is not None or hv_solar is not None:
        solar_watts: float | None = (lv_solar or 0.0) + (hv_solar or 0.0)
    else:
        solar_watts = to_float(lookup_quota(quota, "solarPower", "pvWatts"))

    return {
        "soc": soc,
        "lv_solar_w": lv_solar,
        "hv_solar_w": hv_solar,
        "solar_w": solar_watts,
    }


def extract_shp2_metrics(quota: dict[str, Any]) -> dict[str, float | None]:
    """Extract battery percentage, grid draw, and home load from an SHP2 quota."""
    battery_pct = to_float(
        lookup_quota(
            quota,
            "backupIncreInfo.backupBatPer",
            "backupInfo.backupBatPer",
            "soc",
        )
    )
    grid_watts = to_float(
        lookup_quota(
            quota,
            "wattInfo.gridWatt",
            "gridPower",
            "gridWatts",
            "fromGridPower",
        )
    )
    home_load_watts = to_float(
        lookup_quota(
            quota,
            "wattInfo.allHallWatt",
            "loadInfo.hall1Watt",
            "loadPower",
        )
    )
    return {
        "battery_pct": battery_pct,
        "grid_w": grid_watts,
        "home_load_w": home_load_watts,
    }


def format_metric(value: float | None, unit: str, decimals: int = 0) -> str:
    """Format a numeric telemetry value or return 'N/A' when unavailable."""
    if value is None:
        return "N/A"
    return f"{value:,.{decimals}f} {unit}".strip()


def is_shp2_device(device: dict[str, Any], configured_sn: str) -> bool:
    if configured_sn and device.get("sn") == configured_sn:
        return True
    name = f"{device.get('productName', '')} {device.get('deviceName', '')}".lower()
    return "smart home panel 2" in name or "shp2" in name


def is_dpu_device(device: dict[str, Any]) -> bool:
    name = f"{device.get('productName', '')} {device.get('deviceName', '')}".lower()
    return "delta pro ultra" in name or "dpu" in name


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Query EcoFlow Open API for Smart Home Panel 2 and DELTA Pro Ultra "
            "battery percentage, solar input, and grid draw."
        )
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run with sample SHP2 + 3x DELTA Pro Ultra data (no API keys required).",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Print raw JSON quota payloads returned by /iot-open/sign/device/quota/all.",
    )
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    args = parse_args()

    configured_shp2_sn = os.getenv("ECOFLOW_SHP2_SN", "").strip()
    api_host = os.getenv("ECOFLOW_API_HOST", DEFAULT_API_HOST).strip() or DEFAULT_API_HOST

    if args.mock:
        print("=== EcoFlow Connection Test [MOCK MODE] ===")
        # Exercise HMAC-SHA256 signing logic with sample credentials
        sample_headers = build_signed_headers(
            access_key="mock_access_key",
            secret_key="mock_secret_key",
            params={"sn": configured_shp2_sn or "Y711ZAB4ZE6M0001"},
        )
        print(f"Signature check (HMAC-SHA256): {sample_headers['sign'][:16]}... (64 hex chars)")
        client: EcoFlowClient | MockEcoFlowClient = MockEcoFlowClient(
            shp2_sn=configured_shp2_sn or "Y711ZAB4ZE6M0001"
        )
    else:
        access_key = os.getenv("ECOFLOW_ACCESS_KEY", "").strip()
        secret_key = os.getenv("ECOFLOW_SECRET_KEY", "").strip()
        missing = [
            name
            for name, value in (
                ("ECOFLOW_ACCESS_KEY", access_key),
                ("ECOFLOW_SECRET_KEY", secret_key),
            )
            if not value or value.startswith("your_")
        ]
        if missing:
            print(
                f"Error: Missing or placeholder credentials in .env: {', '.join(missing)}",
                file=sys.stderr,
            )
            print(
                "Copy .env.example to .env and fill in your EcoFlow keys, "
                "or run with --mock to test with sample data.",
                file=sys.stderr,
            )
            return 1

        print(f"=== EcoFlow Connection Test ({api_host}) ===")
        client = EcoFlowClient(
            access_key=access_key,
            secret_key=secret_key,
            base_url=api_host,
        )

    try:
        devices = client.get_device_list()
    except Exception as exc:
        print(f"Failed to fetch device list ({DEVICE_LIST_PATH}): {exc}", file=sys.stderr)
        return 1

    print(f"\nDiscovered Devices ({len(devices)}):")
    if not devices:
        print("  (No devices bound to this EcoFlow account)")
        return 0

    for dev in devices:
        status = "ONLINE" if dev.get("online") == 1 else "OFFLINE"
        print(
            f"  - {dev.get('deviceName') or dev.get('productName', 'Unknown')} "
            f"[{dev.get('productName', 'Unknown')}] | SN: {dev.get('sn')} | {status}"
        )

    shp2_device = next((d for d in devices if is_shp2_device(d, configured_shp2_sn)), None)
    shp2_sn = configured_shp2_sn or (shp2_device["sn"] if shp2_device else "")
    dpu_devices = [d for d in devices if is_dpu_device(d) and d.get("sn") != shp2_sn]

    shp2_metrics: dict[str, float | None] = {
        "battery_pct": None,
        "grid_w": None,
        "home_load_w": None,
    }
    if shp2_sn:
        try:
            shp2_quota = client.get_device_quota_all(shp2_sn)
            shp2_metrics = extract_shp2_metrics(shp2_quota)
            if args.raw:
                print(f"\n--- Raw SHP2 Quota ({shp2_sn}) ---")
                print(json.dumps(shp2_quota, indent=2, sort_keys=True))
        except Exception as exc:
            print(f"\nWarning: Failed to fetch SHP2 quota ({shp2_sn}): {exc}", file=sys.stderr)
    else:
        print(
            "\nWarning: Smart Home Panel 2 not found. Set ECOFLOW_SHP2_SN in .env.",
            file=sys.stderr,
        )

    dpu_results: list[tuple[dict[str, Any], dict[str, float | None]]] = []
    for dev in dpu_devices:
        sn = dev["sn"]
        try:
            quota = client.get_device_quota_all(sn)
            metrics = extract_dpu_metrics(quota)
            dpu_results.append((dev, metrics))
            if args.raw:
                print(f"\n--- Raw DELTA Pro Ultra Quota ({sn}) ---")
                print(json.dumps(quota, indent=2, sort_keys=True))
        except Exception as exc:
            print(f"\nWarning: Failed to fetch quota for {sn}: {exc}", file=sys.stderr)

    # Aggregate solar input across all DELTA Pro Ultra inverters
    solar_values = [m["solar_w"] for _, m in dpu_results if m["solar_w"] is not None]
    total_solar_w = sum(solar_values) if solar_values else None

    # Use SHP2 system battery percentage, or fall back to average DPU SOC
    battery_pct = shp2_metrics["battery_pct"]
    if battery_pct is None:
        soc_values = [m["soc"] for _, m in dpu_results if m["soc"] is not None]
        if soc_values:
            battery_pct = sum(soc_values) / len(soc_values)

    print("\n=== Current System Telemetry ===")
    print(f"  Battery Percentage : {format_metric(battery_pct, '%')}")
    print(f"  Total Solar Input  : {format_metric(total_solar_w, 'W')}")
    print(f"  Grid Draw          : {format_metric(shp2_metrics['grid_w'], 'W')}")
    if shp2_metrics["home_load_w"] is not None:
        print(f"  Home Load          : {format_metric(shp2_metrics['home_load_w'], 'W')}")

    if dpu_results:
        print("\n=== DELTA Pro Ultra Breakdown ===")
        for dev, metrics in dpu_results:
            label = dev.get("deviceName") or dev.get("sn")
            lv_str = format_metric(metrics["lv_solar_w"], "W")
            hv_str = format_metric(metrics["hv_solar_w"], "W")
            print(
                f"  - {label} ({dev.get('sn')}): "
                f"Battery {format_metric(metrics['soc'], '%')} | "
                f"Solar {format_metric(metrics['solar_w'], 'W')} "
                f"(LV: {lv_str}, HV: {hv_str})"
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
