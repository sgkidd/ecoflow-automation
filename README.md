# EcoFlow Automation (Smart Home Panel 2 + 3× DELTA Pro Ultra)

Python automation toolkit and Streamlit dashboard for monitoring and optimizing an **EcoFlow Smart Home Panel 2 (SHP2)** and three **DELTA Pro Ultra** inverters on an **SCE NEM TOU-D-PRIME** rate plan.

## Features

- **EcoFlow Open API Client (`test_connection.py`)**: Implements HMAC-SHA256 request signing and queries `GET /iot-open/sign/device/list` and `GET /iot-open/sign/device/quota/all` for battery SOC, LV/HV DC solar input, grid draw, and home load. Includes `--mock` and `--raw` modes.
- **SCE TOU-D-PRIME Solar-First Optimizer (`tou_solar_optimizer.py`)**:
  - Evaluates charging every 15 minutes during the daytime recharge window (default `8:00 AM–4:00 PM`, configurable e.g. `10:00 AM–4:00 PM`).
  - Projects remaining EcoFlow DC solar input scaled by live cloud cover from the free [Open-Meteo API](https://open-meteo.com/) and calculates the minimum AC grid charge rate (W) needed to finish right at Target SOC (default `95%`) by `4:00 PM`.
  - Locks AC grid charging to `0 W` during **Peak (`4:00 PM–9:00 PM`)** and **Overnight (`9:00 PM–8:00 AM`)** hours.
- **Interactive Dashboard (`dashboard.py`)**:
  - SCE TOU-D-PRIME period badge (`Super Off-Peak` / `Off-Peak` / `Peak`).
  - Top-level telemetry cards and 3-column DELTA Pro Ultra LV/HV solar breakdown.
  - Sliders for Target SOC %, Backup Reserve %, and Recharge Start/End times.
  - Sidebar **Mock Mode** toggle with Sunny / Partly Cloudy / Cloudy weather presets and time-of-day simulation so you can test before API keys are approved.

## Quick Start

1. **Create a virtual environment and install dependencies:**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\pip.exe install -r requirements.txt
   # macOS / Linux:
   .venv/bin/pip install -r requirements.txt
   ```

2. **Configure environment variables (optional for Mock Mode):**
   Copy `.env.example` to `.env` and fill in your EcoFlow developer credentials, Smart Home Panel 2 serial number, and local weather coordinates:
   ```env
   ECOFLOW_ACCESS_KEY=your_access_key_here
   ECOFLOW_SECRET_KEY=your_secret_key_here
   ECOFLOW_SHP2_SN=your_shp2_serial_number_here
   WEATHER_LAT=34.0522
   WEATHER_LON=-118.2437
   WEATHER_LOCATION_NAME=Los Angeles, CA
   WEATHER_TIMEZONE=America/Los_Angeles
   ```

3. **Test connectivity (Mock or Live):**
   ```bash
   python test_connection.py --mock
   # Once .env is configured:
   python test_connection.py
   ```

4. **Launch the Streamlit dashboard:**
   ```bash
   streamlit run dashboard.py
   ```
