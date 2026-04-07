"""
claude_advisor.py — AI-powered energy advisor for New Paltz, NY
Uses Groq (free) as the LLM backend.
Falls back to rule-based messages if no API key.

Free Groq account: https://console.groq.com
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config.settings import SOLAR_SYSTEM, BATTERY, LOCATION

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# ─── Prompt Builder ───────────────────────────────────────────────────────────

def _build_prompt(summary: dict) -> str:
    w  = summary["weather"]
    s  = summary["solar"]
    d  = summary["demand"]
    gs = summary["grid_stress"]

    forecast_lines = []
    for fw in summary.get("forecast_windows", []):
        forecast_lines.append(
            f"  {fw['time'].strftime('%I:%M %p')}: "
            f"stress {fw['stress']}/10 ({fw['level']}) | "
            f"demand {fw['demand_kw']:.1f}kW | "
            f"solar {fw['solar_kw']:.1f}kW"
        )
    forecast_text = "\n".join(forecast_lines) if forecast_lines else "  No forecast data"

    return f"""You are a friendly AI energy advisor for a homeowner in {LOCATION['name']}.
Their home has a {SOLAR_SYSTEM['capacity_kw']}kW solar system and a {BATTERY['capacity_kwh']}kWh battery.

Current situation as of {summary['timestamp']}:

WEATHER:
- Temperature: {w['temperature_c']:.1f}C ({w['temperature_c']*9/5+32:.1f}F)
- Cloud cover: {w['cloud_cover_pct']:.0f}%
- Conditions: {w['weather_main']}
- Wind: {w['wind_speed_ms']:.1f} m/s

SOLAR:
- Generating now: {s['output_kw']:.2f} kW ({s['capacity_pct']:.0f}% of {SOLAR_SYSTEM['capacity_kw']}kW capacity)
- Peak today: {s['peak_kw']:.2f} kW
- Total next 48hr: {s['total_48h_kwh']:.1f} kWh

DEMAND:
- Home using now: {d['current_kw']:.2f} kW (driven by: {d['driver']})
- Peak demand: {d['peak_kw']:.2f} kW
- Total next 48hr: {d['total_48h_kwh']:.1f} kWh

GRID STRESS:
- Current score: {gs['score']}/10 ({gs['level']})
- Drawing from grid: {gs['net_grid_draw_kw']:.2f} kW
- Tonight peak stress: {gs['peak_score']}/10 at {gs['peak_time']}
- Recommended battery action: {gs['battery_action']}

48-HOUR FORECAST:
{forecast_text}

BATTERY:
- Capacity: {BATTERY['capacity_kwh']} kWh
- Safe range: {BATTERY['min_soc']*100:.0f}% to {BATTERY['max_soc']*100:.0f}%

Write a friendly helpful message to the homeowner.
Rules:
- Use Fahrenheit for temperature (they are in New York)
- Be specific with numbers from the data above
- Keep it under 120 words
- Write in natural conversational sentences, no bullet points
- End with exactly one clear action they should take right now"""


# ─── Rule-Based Fallback ──────────────────────────────────────────────────────

def _rule_based_fallback(summary: dict) -> str:
    gs = summary["grid_stress"]
    s  = summary["solar"]
    d  = summary["demand"]
    w  = summary["weather"]
    temp_f = w['temperature_c'] * 9/5 + 32

    if gs["level"] == "CRITICAL":
        return (
            f"CRITICAL ALERT: Grid stress at {gs['score']}/10. "
            f"It's {temp_f:.0f}F outside and demand is {d['current_kw']:.1f}kW. "
            f"Discharge your battery to the grid now and avoid all "
            f"high-load appliances (dryer, oven, EV charger) immediately."
        )
    elif gs["level"] == "HIGH":
        return (
            f"High grid stress ({gs['score']}/10) expected at {gs['peak_time']}. "
            f"At {temp_f:.0f}F your heating is drawing {d['current_kw']:.1f}kW. "
            f"Solar is producing {s['output_kw']:.1f}kW but won't be enough tonight. "
            f"Charge your battery to 90% right now before the peak hits."
        )
    elif gs["level"] == "MODERATE":
        return (
            f"Moderate grid stress ({gs['score']}/10) — heads up for {gs['peak_time']}. "
            f"Your panels are generating {s['output_kw']:.1f}kW at {temp_f:.0f}F. "
            f"Peak stress hits {gs['peak_score']}/10 tonight — "
            f"consider charging your battery now to prepare."
        )
    else:
        return (
            f"Grid is healthy right now ({gs['score']}/10). "
            f"At {temp_f:.0f}F your panels are generating {s['output_kw']:.1f}kW "
            f"({s['capacity_pct']:.0f}% capacity). "
            f"Heads up — stress rises to {gs['peak_score']}/10 at {gs['peak_time']} tonight. "
            f"Charge your battery now while solar is producing to prepare for the evening peak."
        )


# ─── Groq API Call ────────────────────────────────────────────────────────────

def get_ai_advice(summary: dict) -> str:
    """
    Sends pipeline summary to Groq and returns plain English advice.
    Falls back to rule-based message if no key or API error.
    """
    if not summary:
        return "Unable to generate advice — pipeline data missing."

    api_key = os.getenv("GROQ_API_KEY", "")

    if not api_key or api_key in ("your_groq_key_here", ""):
        logger.warning("No Groq API key found — using rule-based fallback")
        logger.warning("Get a free key at https://console.groq.com")
        return _rule_based_fallback(summary)

    try:
        from groq import Groq

        client   = Groq(api_key=api_key)
        prompt   = _build_prompt(summary)

        logger.info("Calling Groq API (llama-3.1-8b-instant)...")

        response = client.chat.completions.create(
            model       = "llama-3.1-8b-instant",
            messages    = [{"role": "user", "content": prompt}],
            max_tokens  = 300,
            temperature = 0.7,
        )

        advice      = response.choices[0].message.content.strip()
        tokens_used = response.usage.total_tokens
        logger.info(f"Groq advice generated — {len(advice.split())} words, {tokens_used} tokens")
        return advice

    except ImportError:
        logger.error("Groq package not installed. Run: pip install groq")
        return _rule_based_fallback(summary)
    except Exception as e:
        logger.error(f"Groq API error: {e}")
        return _rule_based_fallback(summary)


# ─── Quick Test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n=== Testing AI Energy Advisor ===\n")

    from engine.pipeline import run_pipeline
    summary = run_pipeline()

    if summary:
        print("\n" + "-"*60)
        print("MESSAGE TO HOMEOWNER:")
        print("-"*60 + "\n")

        advice = get_ai_advice(summary)
        print(advice)

        print("\n" + "-"*60)

        api_key = os.getenv("GROQ_API_KEY", "")
        if api_key and api_key not in ("your_groq_key_here", ""):
            print("Generated by Groq AI (llama-3.1-8b-instant) — FREE")
        else:
            print("Rule-based fallback active")
            print("Get free key at: https://console.groq.com")

        print(f"\nPipeline Summary:")
        print(f"  Stress  : {summary['grid_stress']['score']}/10 ({summary['grid_stress']['level']})")
        print(f"  Solar   : {summary['solar']['output_kw']} kW")
        print(f"  Demand  : {summary['demand']['current_kw']} kW")
        print(f"  Action  : {summary['grid_stress']['battery_action']}")
        print(f"  Peak    : {summary['grid_stress']['peak_score']}/10 at {summary['grid_stress']['peak_time']}")
    else:
        print("Pipeline failed")