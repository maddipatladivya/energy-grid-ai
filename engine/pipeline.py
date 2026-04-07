"""
pipeline.py — Master pipeline runner for Energy Grid AI
Runs all steps in sequence: weather → solar → demand → stress → store

Call run_pipeline() once manually or let the scheduler call it every 30 min.
"""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.weather_poller   import poll_weather
from models.solar_forecast  import compute_solar_forecast
from models.demand_forecast import compute_demand_forecast
from engine.grid_stress     import compute_grid_stress
from data.store             import init_db, save_weather_snapshot, save_grid_stress

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def run_pipeline() -> dict:
    """
    Runs the full pipeline in sequence.
    Returns a summary dict consumed by the API and advisor.
    """
    eastern = ZoneInfo("America/New_York")
    logger.info("═══ Pipeline run started ═══")

    # Step 1: Weather
    snapshot = poll_weather()
    if not snapshot:
        logger.error("Pipeline aborted — weather poll failed")
        return {}

    # Step 2: Solar forecast
    solar = compute_solar_forecast(snapshot)

    # Step 3: Demand forecast
    demand = compute_demand_forecast(snapshot)

    # Step 4: Grid stress
    stress = compute_grid_stress(solar, demand, snapshot)

    # Step 5: Save everything to DB
    init_db()
    save_weather_snapshot(snapshot)
    save_grid_stress(
        stress_score    = stress.stress_score,
        stress_level    = stress.stress_level,
        solar_output_kw = stress.solar_output_kw,
        demand_kw       = stress.demand_kw,
        notes           = stress.recommendation,
    )

    # Step 6: Build summary dict for API + advisor
    now_local = snapshot.current.timestamp.astimezone(eastern)
    summary = {
        "timestamp":         now_local.strftime("%Y-%m-%d %I:%M %p %Z"),
        "location":          snapshot.location_name,
        "weather": {
            "temperature_c":   snapshot.current.temperature_c,
            "cloud_cover_pct": snapshot.current.cloud_cover_pct,
            "weather_main":    snapshot.current.weather_main,
            "wind_speed_ms":   snapshot.current.wind_speed_ms,
        },
        "solar": {
            "output_kw":       solar.current_output_kw,
            "capacity_pct":    round(solar.capacity_factor * 100, 1),
            "peak_kw":         solar.peak_output_kw,
            "total_48h_kwh":   solar.forecast_kwh_48h,
        },
        "demand": {
            "current_kw":      demand.current_demand_kw,
            "driver":          demand.demand_driver,
            "peak_kw":         demand.peak_demand_kw,
            "total_48h_kwh":   demand.forecast_kwh_48h,
        },
        "grid_stress": {
            "score":           stress.stress_score,
            "level":           stress.stress_level,
            "net_grid_draw_kw":stress.net_grid_draw_kw,
            "battery_action":  stress.battery_action,
            "peak_score":      stress.peak_stress_score,
            "peak_time":       stress.peak_stress_time.astimezone(eastern).strftime("%I:%M %p"),
            "recommendation":  stress.recommendation,
        },
        "forecast_windows":  stress.forecast_windows,
    }

    logger.info(
        f"═══ Pipeline complete — "
        f"Stress: {stress.stress_score}/10 ({stress.stress_level}) | "
        f"Action: {stress.battery_action} ═══"
    )

    return summary


if __name__ == "__main__":
    print("\n=== Running Full Pipeline ===\n")
    result = run_pipeline()

    if result:
        eastern = ZoneInfo("America/New_York")
        print(f"\n✅ Full pipeline successful!")
        print(f"   Location  : {result['location']}")
        print(f"   Time      : {result['timestamp']}")
        print(f"   Temp      : {result['weather']['temperature_c']}°C")
        print(f"   Solar     : {result['solar']['output_kw']} kW")
        print(f"   Demand    : {result['demand']['current_kw']} kW")
        print(f"   Stress    : {result['grid_stress']['score']}/10 ({result['grid_stress']['level']})")
        print(f"   Action    : {result['grid_stress']['battery_action']}")
        print(f"   Peak risk : {result['grid_stress']['peak_score']}/10 at {result['grid_stress']['peak_time']}")
        print(f"\n   Recommendation:")
        print(f"   {result['grid_stress']['recommendation']}")
    else:
        print("❌ Pipeline failed")