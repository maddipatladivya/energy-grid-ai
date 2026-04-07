"""
solar_forecast.py — Computes solar PV output for New Paltz, NY
Uses PVLib for accurate sun position + irradiance math.

Given a WeatherSnapshot, returns:
  - current kWh output
  - 48hr forecast of kWh output per 3hr interval
"""

import pvlib
import pandas as pd
import logging
from datetime import datetime, timezone
from dataclasses import dataclass

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import LOCATION, SOLAR_SYSTEM

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# ─── Output Data Structure ────────────────────────────────────────────────────

@dataclass
class SolarForecast:
    """Solar output forecast for current + 48hr window."""
    current_output_kw:    float        # kW being generated right now
    current_output_kwh:   float        # kWh over next 30 min window
    peak_output_kw:       float        # max kW in next 48hrs
    peak_output_time:     datetime     # when peak generation occurs
    forecast_kwh_48h:     float        # total kWh expected next 48hrs
    hourly_forecast:      list[dict]   # list of {time, kw, kwh} dicts
    is_generating:        bool         # True if panels are producing now
    capacity_factor:      float        # 0-1, how hard panels are working

    def summary(self) -> str:
        if not self.is_generating:
            return "Solar panels offline (night or zero irradiance)"
        return (
            f"Generating {self.current_output_kw:.2f} kW now "
            f"({self.capacity_factor*100:.0f}% of {SOLAR_SYSTEM['capacity_kw']} kW capacity). "
            f"Peak today: {self.peak_output_kw:.2f} kW at "
            f"{self.peak_output_time.strftime('%I:%M %p')}. "
            f"Total next 48hr: {self.forecast_kwh_48h:.1f} kWh."
        )


# ─── Core Solar Math ──────────────────────────────────────────────────────────

def _get_location() -> pvlib.location.Location:
    """Build PVLib Location object from settings."""
    return pvlib.location.Location(
        latitude  = LOCATION["lat"],
        longitude = LOCATION["lon"],
        tz        = LOCATION["timezone"],
        altitude  = LOCATION["altitude"],
        name      = LOCATION["name"],
    )


def _cloud_to_irradiance(cloud_cover_pct: float, ghi_clear: float) -> float:
    """
    Convert cloud cover % to actual Global Horizontal Irradiance (W/m²).
    Uses a simple but effective empirical formula.
    0% cloud = full clear sky GHI
    100% cloud = ~10% of clear sky GHI (panels still produce a little)
    """
    cloud_factor = 1.0 - (cloud_cover_pct / 100.0) * 0.9
    return max(0.0, ghi_clear * cloud_factor)


def _irradiance_to_kw(ghi: float) -> float:
    """
    Convert irradiance (W/m²) to panel output (kW).
    Applies panel efficiency, tilt correction, and inverter loss.
    """
    s = SOLAR_SYSTEM
    # Tilt correction — panels tilted at 37° in New Paltz catch more sun
    # Simple cosine correction for tilt vs horizontal
    import math
    tilt_rad = math.radians(s["tilt_deg"])
    tilt_factor = math.cos(tilt_rad) + math.sin(tilt_rad) * 0.5  # approx
    tilt_factor = min(tilt_factor, 1.2)  # cap at 20% gain

    panel_area_m2 = (s["capacity_kw"] * 1000) / (1000 * s["panel_efficiency"])
    output_w = ghi * tilt_factor * panel_area_m2 * s["panel_efficiency"] * s["inverter_eff"]
    output_kw = output_w / 1000.0
    return min(output_kw, s["capacity_kw"])  # cap at rated capacity


# ─── Main Forecast Function ───────────────────────────────────────────────────

def compute_solar_forecast(snapshot) -> SolarForecast:
    """
    Main function — takes a WeatherSnapshot, returns a SolarForecast.
    Called after every weather poll.
    """
    loc = _get_location()

    # ── Current output ────────────────────────────────────────────────────────
    now = snapshot.current.timestamp
    times_now = pd.DatetimeIndex([now])

    # Get clear-sky irradiance for New Paltz right now
    clearsky_now = loc.get_clearsky(times_now)
    ghi_clear_now = float(clearsky_now["ghi"].iloc[0])

    # Apply cloud cover reduction
    ghi_actual_now = _cloud_to_irradiance(
        snapshot.current.cloud_cover_pct, ghi_clear_now
    )

    current_kw  = _irradiance_to_kw(ghi_actual_now) if snapshot.current.is_daytime else 0.0
    current_kwh = current_kw * 0.5   # 30-min window = half an hour

    # ── 48hr forecast ─────────────────────────────────────────────────────────
    hourly_forecast = []
    total_kwh_48h   = 0.0
    peak_kw         = 0.0
    peak_time       = now

    for point in snapshot.forecast:
        times_pt  = pd.DatetimeIndex([point.timestamp])
        cs_pt     = loc.get_clearsky(times_pt)
        ghi_clear = float(cs_pt["ghi"].iloc[0])
        ghi_actual = _cloud_to_irradiance(point.cloud_cover_pct, ghi_clear)

        kw  = _irradiance_to_kw(ghi_actual) if point.is_daytime else 0.0
        kwh = kw * 3.0   # each forecast point covers a 3hr window

        hourly_forecast.append({
            "time":          point.timestamp,
            "cloud_pct":     point.cloud_cover_pct,
            "ghi_clear_wm2": round(ghi_clear, 1),
            "ghi_actual_wm2":round(ghi_actual, 1),
            "output_kw":     round(kw, 3),
            "output_kwh":    round(kwh, 3),
            "is_daytime":    point.is_daytime,
        })

        total_kwh_48h += kwh
        if kw > peak_kw:
            peak_kw   = kw
            peak_time = point.timestamp

    capacity_factor = current_kw / SOLAR_SYSTEM["capacity_kw"] if current_kw > 0 else 0.0

    forecast = SolarForecast(
        current_output_kw  = round(current_kw, 3),
        current_output_kwh = round(current_kwh, 3),
        peak_output_kw     = round(peak_kw, 3),
        peak_output_time   = peak_time,
        forecast_kwh_48h   = round(total_kwh_48h, 2),
        hourly_forecast    = hourly_forecast,
        is_generating      = current_kw > 0.01,
        capacity_factor    = round(capacity_factor, 3),
    )

    logger.info(
        f"Solar forecast — Now: {forecast.current_output_kw:.2f} kW "
        f"({forecast.capacity_factor*100:.0f}% capacity) | "
        f"48hr total: {forecast.forecast_kwh_48h:.1f} kWh | "
        f"Peak: {forecast.peak_output_kw:.2f} kW"
    )

    return forecast


# ─── Quick Test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n=== Testing Solar Forecast ===\n")

    from data.weather_poller import poll_weather
    snapshot = poll_weather()

    if snapshot:
        forecast = compute_solar_forecast(snapshot)

        print(f"\n✅ Solar Forecast for {LOCATION['name']}")
        print(f"\n   RIGHT NOW:")
        print(f"   Output         : {forecast.current_output_kw:.3f} kW")
        print(f"   Output (30min) : {forecast.current_output_kwh:.3f} kWh")
        print(f"   Capacity use   : {forecast.capacity_factor*100:.1f}%")
        print(f"   Generating     : {forecast.is_generating}")
        print(f"\n   NEXT 48 HOURS:")
        print(f"   Total expected : {forecast.forecast_kwh_48h:.1f} kWh")
        print(f"   Peak output    : {forecast.peak_output_kw:.2f} kW")
        print(f"   Peak time      : {forecast.peak_output_time.strftime('%Y-%m-%d %I:%M %p %Z')}")
        print(f"\n   Summary: {forecast.summary()}")
        print(f"\n   Hourly breakdown (next 6 forecast points):")
        print(f"   {'Time':<25} {'Cloud':>6} {'GHI Clear':>10} {'GHI Actual':>11} {'Output kW':>10}")
        print(f"   {'-'*68}")
        for pt in forecast.hourly_forecast[:6]:
            print(
                f"   {str(pt['time']):<25} "
                f"{pt['cloud_pct']:>5.0f}% "
                f"{pt['ghi_clear_wm2']:>9.1f} "
                f"{pt['ghi_actual_wm2']:>10.1f} "
                f"{pt['output_kw']:>9.3f} kW"
            )
    else:
        print("❌ Weather poll failed")