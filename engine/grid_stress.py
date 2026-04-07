"""
grid_stress.py — Computes grid stress score (0-10) for New Paltz, NY
Combines solar forecast + demand forecast into a single actionable score.

Score breakdown:
  0-3  → LOW      → grid healthy, no action needed
  3-6  → MODERATE → pre-charge battery recommended
  6-8  → HIGH     → charge NOW, reduce non-essential load
  8-10 → CRITICAL → blackout risk, emergency response
"""

import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import LOCATION, SOLAR_SYSTEM, BATTERY, STRESS_THRESHOLDS

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# ─── Output Data Structure ────────────────────────────────────────────────────

@dataclass
class GridStressResult:
    """Full grid stress analysis for current moment + 48hr outlook."""
    # Current moment
    stress_score:        float    # 0.0 - 10.0
    stress_level:        str      # LOW / MODERATE / HIGH / CRITICAL
    solar_output_kw:     float    # what panels are generating now
    demand_kw:           float    # what the home needs now
    net_grid_draw_kw:    float    # demand - solar (positive = drawing from grid)
    battery_action:      str      # CHARGE / DISCHARGE / HOLD
    recommendation:      str      # one-line action for customer

    # 48hr outlook
    peak_stress_score:   float    # worst stress in next 48hrs
    peak_stress_time:    datetime # when worst stress hits
    forecast_windows:    list[dict] = field(default_factory=list)

    def is_emergency(self) -> bool:
        return self.stress_score >= STRESS_THRESHOLDS["high"]

    def color(self) -> str:
        """For dashboard display."""
        colors = {"LOW": "green", "MODERATE": "yellow",
                  "HIGH": "orange", "CRITICAL": "red"}
        return colors.get(self.stress_level, "gray")


# ─── Stress Score Calculator ──────────────────────────────────────────────────

def _calculate_stress_score(
    demand_kw: float,
    solar_kw: float,
    temperature_c: float,
    dt_utc: datetime,
) -> float:
    """
    Calculate stress score 0-10 from demand, solar, temp and time.

    Components:
      1. Net load ratio  — how hard the grid is working (0-5 points)
      2. Temperature     — extreme cold/heat multiplier (0-2 points)
      3. Time of day     — peak hour risk (0-2 points)
      4. Solar gap       — low solar during high demand (0-1 point)
    """
    eastern = ZoneInfo("America/New_York")
    dt_local = dt_utc.astimezone(eastern)
    hour = dt_local.hour

    # Component 1: Net load ratio (main driver, 0-5 pts)
    # How much of demand is NOT covered by solar
    net_draw = max(0.0, demand_kw - solar_kw)
    max_expected_demand = 6.0   # max residential kW for New Paltz home
    net_ratio = min(net_draw / max_expected_demand, 1.0)
    score_net = net_ratio * 5.0

    # Component 2: Temperature extremes (0-2 pts)
    # Very cold or very hot = grid stress from everyone's HVAC
    score_temp = 0.0
    if temperature_c < 0:
        score_temp = min(abs(temperature_c) / 10.0, 1.0) * 2.0  # below 0°C
    elif temperature_c > 28:
        score_temp = min((temperature_c - 28) / 10.0, 1.0) * 2.0  # above 28°C

    # Component 3: Peak hour risk (0-2 pts)
    # 5-9pm is the most dangerous window for grid stability
    score_time = 0.0
    if 17 <= hour <= 21:
        score_time = 2.0   # full evening peak penalty
    elif 7 <= hour <= 9:
        score_time = 1.0   # morning peak, less severe

    # Component 4: Solar gap penalty (0-1 pt)
    # High demand + low/no solar = extra grid pressure
    score_solar = 0.0
    if demand_kw > 2.0 and solar_kw < 0.5:
        score_solar = 1.0   # demanding with no solar backup

    raw_score = score_net + score_temp + score_time + score_solar
    return round(min(raw_score, 10.0), 2)


def _score_to_level(score: float) -> str:
    """Convert numeric score to human-readable level."""
    if score < STRESS_THRESHOLDS["low"]:
        return "LOW"
    elif score < STRESS_THRESHOLDS["moderate"]:
        return "MODERATE"
    elif score < STRESS_THRESHOLDS["high"]:
        return "HIGH"
    else:
        return "CRITICAL"


def _battery_action(score: float, solar_kw: float, demand_kw: float) -> tuple[str, str]:
    """
    Decide what the battery should do + one-line recommendation.
    Returns (action, recommendation).
    """
    if score >= STRESS_THRESHOLDS["high"]:
        return (
            "DISCHARGE",
            "Grid under high stress — discharging battery to reduce grid draw. "
            "Avoid running high-load appliances (dryer, oven, EV charger)."
        )
    elif score >= STRESS_THRESHOLDS["moderate"]:
        if solar_kw > 1.0:
            return (
                "CHARGE",
                "Moderate stress ahead — charging battery from solar now "
                "before evening peak hits."
            )
        else:
            return (
                "HOLD",
                "Moderate stress — conserving battery. "
                "Consider shifting laundry/dishwasher to off-peak hours."
            )
    else:
        if solar_kw > 1.5:
            return (
                "CHARGE",
                "Grid healthy and solar producing well — "
                "good time to charge battery and run high-load appliances."
            )
        else:
            return (
                "HOLD",
                "Grid healthy — no action needed. "
                "Battery holding charge for evening peak."
            )


# ─── Main Function ────────────────────────────────────────────────────────────

def compute_grid_stress(solar_forecast, demand_forecast, snapshot) -> GridStressResult:
    """
    Main function — combines solar + demand forecasts into a stress result.
    Called after every poll cycle.
    """
    # Current stress
    current_score = _calculate_stress_score(
        demand_kw     = demand_forecast.current_demand_kw,
        solar_kw      = solar_forecast.current_output_kw,
        temperature_c = snapshot.current.temperature_c,
        dt_utc        = snapshot.current.timestamp,
    )
    current_level  = _score_to_level(current_score)
    net_draw       = demand_forecast.current_demand_kw - solar_forecast.current_output_kw
    action, recommendation = _battery_action(
        current_score,
        solar_forecast.current_output_kw,
        demand_forecast.current_demand_kw,
    )

    # 48hr forecast windows
    forecast_windows = []
    peak_score = current_score
    peak_time  = snapshot.current.timestamp

    solar_pts  = solar_forecast.hourly_forecast
    demand_pts = demand_forecast.hourly_forecast
    weather_pts = snapshot.forecast

    for i in range(min(len(solar_pts), len(demand_pts), len(weather_pts))):
        s = solar_pts[i]
        d = demand_pts[i]
        w = weather_pts[i]

        score = _calculate_stress_score(
            demand_kw     = d["demand_kw"],
            solar_kw      = s["output_kw"],
            temperature_c = w.temperature_c,
            dt_utc        = w.timestamp,
        )
        level = _score_to_level(score)
        eastern = ZoneInfo("America/New_York")
        local_time = w.timestamp.astimezone(eastern)

        forecast_windows.append({
            "time":       local_time,
            "stress":     score,
            "level":      level,
            "demand_kw":  d["demand_kw"],
            "solar_kw":   s["output_kw"],
            "net_kw":     round(d["demand_kw"] - s["output_kw"], 3),
            "driver":     d["driver"],
        })

        if score > peak_score:
            peak_score = score
            peak_time  = w.timestamp

    result = GridStressResult(
        stress_score      = current_score,
        stress_level      = current_level,
        solar_output_kw   = solar_forecast.current_output_kw,
        demand_kw         = demand_forecast.current_demand_kw,
        net_grid_draw_kw  = round(net_draw, 3),
        battery_action    = action,
        recommendation    = recommendation,
        peak_stress_score = round(peak_score, 2),
        peak_stress_time  = peak_time,
        forecast_windows  = forecast_windows,
    )

    logger.info(
        f"Grid stress — Score: {result.stress_score}/10 ({result.stress_level}) | "
        f"Solar: {result.solar_output_kw:.2f} kW | "
        f"Demand: {result.demand_kw:.2f} kW | "
        f"Net draw: {result.net_grid_draw_kw:.2f} kW | "
        f"Action: {result.battery_action}"
    )

    return result


# ─── Quick Test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n=== Testing Grid Stress Engine ===\n")

    from data.weather_poller import poll_weather
    from models.solar_forecast import compute_solar_forecast
    from models.demand_forecast import compute_demand_forecast
    from data.store import init_db, save_grid_stress

    snapshot = poll_weather()

    if snapshot:
        solar  = compute_solar_forecast(snapshot)
        demand = compute_demand_forecast(snapshot)
        result = compute_grid_stress(solar, demand, snapshot)

        # Save to DB
        init_db()
        save_grid_stress(
            result.stress_score,
            result.stress_level,
            result.solar_output_kw,
            result.demand_kw,
        )

        eastern = ZoneInfo("America/New_York")
        now_local = snapshot.current.timestamp.astimezone(eastern)

        print(f"✅ Grid Stress for {LOCATION['name']}")
        print(f"   As of: {now_local.strftime('%Y-%m-%d %I:%M %p %Z')}\n")
        print(f"   ┌─────────────────────────────────────┐")
        print(f"   │  STRESS SCORE:  {result.stress_score:<4}/10  [{result.stress_level:<8}] │")
        print(f"   │  Solar now:     {result.solar_output_kw:<6.2f} kW              │")
        print(f"   │  Demand now:    {result.demand_kw:<6.2f} kW              │")
        print(f"   │  Grid draw:     {result.net_grid_draw_kw:<6.2f} kW              │")
        print(f"   │  Battery:       {result.battery_action:<8}                │")
        print(f"   └─────────────────────────────────────┘")
        print(f"\n   📋 Recommendation:")
        print(f"   {result.recommendation}")
        print(f"\n   48hr Outlook:")
        print(f"   Peak stress: {result.peak_stress_score}/10 at "
              f"{result.peak_stress_time.astimezone(eastern).strftime('%I:%M %p')}")
        print(f"\n   {'Time':<22} {'Stress':>7} {'Level':<10} "
              f"{'Demand':>8} {'Solar':>7} {'Net':>7}")
        print(f"   {'-'*68}")
        for w in result.forecast_windows:
            print(
                f"   {w['time'].strftime('%m/%d %I:%M %p'):<22} "
                f"{w['stress']:>6.1f}/10 "
                f"{w['level']:<10} "
                f"{w['demand_kw']:>6.2f}kW "
                f"{w['solar_kw']:>6.2f}kW "
                f"{w['net_kw']:>6.2f}kW"
            )
    else:
        print("❌ Weather poll failed")