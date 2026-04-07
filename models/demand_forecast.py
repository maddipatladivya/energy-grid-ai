"""
demand_forecast.py — Estimates electricity demand for New Paltz, NY
Phase 1: Rule-based model (no training data needed)
Phase 2: Will be replaced with XGBoost trained on EIA data

Demand drivers modeled:
  - Base load (always-on appliances)
  - Temperature-driven HVAC load
  - Time-of-day peaks (morning routine, evening return)
  - Weekend vs weekday patterns
  - Seasonal adjustments for Northeast US
"""

import logging
from datetime import datetime, timezone
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import LOCATION

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# ─── New Paltz / Hudson Valley Grid Constants ─────────────────────────────────
# Based on NYISO Zone G (Hudson Valley) typical residential load profiles
BASE_LOAD_KW        = 1.2    # always-on: fridge, standby, router, lights
PEAK_MORNING_KW     = 1.8    # 6-9am: shower, breakfast, EV charging
PEAK_EVENING_KW     = 2.4    # 5-9pm: cooking, TV, laundry, EV charging
HVAC_PER_DEGREE_KW  = 0.15   # extra kW per degree above/below comfort zone
COMFORT_TEMP_C      = 20.0   # 68°F — typical thermostat setting
HEATING_THRESHOLD_C = 15.0   # below this → heating kicks in
COOLING_THRESHOLD_C = 24.0   # above this → AC kicks in


# ─── Output Data Structure ────────────────────────────────────────────────────

@dataclass
class DemandForecast:
    """Electricity demand forecast for current + 48hr window."""
    current_demand_kw:   float        # estimated kW demand right now
    peak_demand_kw:      float        # highest demand in next 48hrs
    peak_demand_time:    datetime     # when peak demand hits
    forecast_kwh_48h:    float        # total kWh consumed next 48hrs
    hourly_forecast:     list[dict]   # {time, demand_kw, drivers} per interval
    demand_driver:       str          # main driver right now (HVAC/peak/base)

    def summary(self) -> str:
        return (
            f"Current demand: {self.current_demand_kw:.2f} kW "
            f"(driven by: {self.demand_driver}). "
            f"Peak: {self.peak_demand_kw:.2f} kW at "
            f"{self.peak_demand_time.strftime('%I:%M %p')}. "
            f"Total next 48hr: {self.forecast_kwh_48h:.1f} kWh."
        )


# ─── Demand Model ─────────────────────────────────────────────────────────────

def _estimate_demand_kw(temperature_c: float, dt_utc: datetime) -> tuple[float, str]:
    """
    Estimate electricity demand in kW at a given temperature and time.
    Returns (demand_kw, demand_driver_label).
    """
    # Convert UTC to Eastern Time for local hour/weekday
    eastern = ZoneInfo("America/New_York")
    dt_local = dt_utc.astimezone(eastern)
    hour    = dt_local.hour
    weekday = dt_local.weekday()   # 0=Monday, 6=Sunday
    month   = dt_local.month

    # 1. Start with base load
    demand_kw = BASE_LOAD_KW
    driver    = "base load"

    # 2. Time-of-day peaks
    if 6 <= hour <= 9:
        demand_kw += PEAK_MORNING_KW
        driver = "morning peak"
    elif 17 <= hour <= 21:
        demand_kw += PEAK_EVENING_KW
        driver = "evening peak"
    elif 22 <= hour or hour <= 5:
        demand_kw *= 0.7    # overnight reduction
        driver = "overnight low"

    # 3. Weekend slight reduction (people home but spread across day)
    if weekday >= 5:
        demand_kw *= 0.9

    # 4. HVAC load — heating
    if temperature_c < HEATING_THRESHOLD_C:
        heating_load = (HEATING_THRESHOLD_C - temperature_c) * HVAC_PER_DEGREE_KW
        demand_kw += heating_load
        if heating_load > 0.5:
            driver = "heating load"

    # 5. HVAC load — cooling (rare in New Paltz but happens Jul-Aug)
    elif temperature_c > COOLING_THRESHOLD_C:
        cooling_load = (temperature_c - COOLING_THRESHOLD_C) * HVAC_PER_DEGREE_KW
        demand_kw += cooling_load
        if cooling_load > 0.5:
            driver = "cooling load"

    # 6. Seasonal adjustment for Northeast US
    # Winter (Dec-Feb): more lighting, electric heat backup
    if month in (12, 1, 2):
        demand_kw *= 1.15
    # Summer (Jun-Aug): AC risk window
    elif month in (6, 7, 8):
        demand_kw *= 1.10

    return round(demand_kw, 3), driver


# ─── Main Forecast Function ───────────────────────────────────────────────────

def compute_demand_forecast(snapshot) -> DemandForecast:
    """
    Main function — takes a WeatherSnapshot, returns a DemandForecast.
    Called after every weather poll alongside compute_solar_forecast().
    """
    # Current demand
    current_kw, current_driver = _estimate_demand_kw(
        snapshot.current.temperature_c,
        snapshot.current.timestamp,
    )

    # 48hr forecast
    hourly_forecast = []
    total_kwh_48h   = 0.0
    peak_kw         = current_kw
    peak_time       = snapshot.current.timestamp

    for point in snapshot.forecast:
        kw, driver = _estimate_demand_kw(point.temperature_c, point.timestamp)
        kwh = kw * 3.0   # each forecast point = 3hr window

        hourly_forecast.append({
            "time":       point.timestamp,
            "temp_c":     point.temperature_c,
            "demand_kw":  kw,
            "demand_kwh": round(kwh, 3),
            "driver":     driver,
        })

        total_kwh_48h += kwh
        if kw > peak_kw:
            peak_kw   = kw
            peak_time = point.timestamp

    forecast = DemandForecast(
        current_demand_kw  = current_kw,
        peak_demand_kw     = round(peak_kw, 3),
        peak_demand_time   = peak_time,
        forecast_kwh_48h   = round(total_kwh_48h, 2),
        hourly_forecast    = hourly_forecast,
        demand_driver      = current_driver,
    )

    logger.info(
        f"Demand forecast — Now: {forecast.current_demand_kw:.2f} kW "
        f"({forecast.demand_driver}) | "
        f"Peak: {forecast.peak_demand_kw:.2f} kW | "
        f"48hr total: {forecast.forecast_kwh_48h:.1f} kWh"
    )

    return forecast


# ─── Quick Test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n=== Testing Demand Forecast ===\n")

    from data.weather_poller import poll_weather
    snapshot = poll_weather()

    if snapshot:
        forecast = compute_demand_forecast(snapshot)

        print(f"\n✅ Demand Forecast for {LOCATION['name']}")
        print(f"\n   RIGHT NOW:")
        print(f"   Demand       : {forecast.current_demand_kw:.3f} kW")
        print(f"   Driven by    : {forecast.demand_driver}")
        print(f"\n   NEXT 48 HOURS:")
        print(f"   Total demand : {forecast.forecast_kwh_48h:.1f} kWh")
        print(f"   Peak demand  : {forecast.peak_demand_kw:.2f} kW")
        print(f"   Peak time    : {forecast.peak_demand_time.strftime('%Y-%m-%d %I:%M %p')}")
        print(f"\n   Summary: {forecast.summary()}")
        print(f"\n   Hourly breakdown (next 6 forecast points):")
        print(f"   {'Time (Eastern)':<25} {'Temp':>6} {'Demand':>8} {'Driver':<20}")
        print(f"   {'-'*65}")

        eastern = ZoneInfo("America/New_York")
        for pt in forecast.hourly_forecast[:6]:
            local_time = pt['time'].astimezone(eastern)
            print(
                f"   {local_time.strftime('%Y-%m-%d %I:%M %p'):<25} "
                f"{pt['temp_c']:>5.1f}°C "
                f"{pt['demand_kw']:>7.3f} kW "
                f"  {pt['driver']:<20}"
            )
    else:
        print("❌ Weather poll failed")