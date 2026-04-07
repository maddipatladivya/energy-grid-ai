"""
api/main.py — FastAPI server for Energy Grid AI
Exposes the full pipeline as REST endpoints.

Start server:
    uvicorn api.main:app --reload --port 8000

Endpoints:
    GET /              → health check
    GET /status        → run full pipeline + get AI advice
    GET /forecast      → 48hr forecast windows
    GET /history       → last 24hr of DB readings
    GET /stress        → current stress score only (lightweight)
"""

import logging
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.pipeline      import run_pipeline
from advisor.claude_advisor import get_ai_advice
from data.store           import init_db, get_recent_weather, get_db_stats

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# ─── App Setup ────────────────────────────────────────────────────────────────

app = FastAPI(
    title       = "Energy Grid AI — New Paltz, NY",
    description = "Real-time solar + demand forecasting with AI advisor",
    version     = "1.0.0",
)

# Allow React frontend to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins     = ["*"],
    allow_methods     = ["*"],
    allow_headers     = ["*"],
)

# Init DB on startup
@app.on_event("startup")
async def startup():
    init_db()
    logger.info("Energy Grid AI API started")


# ─── Endpoints ────────────────────────────────────────────────────────────────

@app.get("/")
def health_check():
    """Quick health check — confirms API is running."""
    return {
        "status":  "online",
        "service": "Energy Grid AI",
        "location": "New Paltz, NY",
        "time":    datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %I:%M %p %Z"),
    }


@app.get("/status")
def get_full_status():
    """
    Runs the full pipeline and returns everything:
    weather + solar + demand + stress score + AI advice.
    This is the main endpoint the dashboard will call.
    """
    try:
        logger.info("API /status called — running pipeline")
        summary = run_pipeline()

        if not summary:
            raise HTTPException(status_code=503, detail="Pipeline failed — check weather API key")

        advice = get_ai_advice(summary)

        return {
            "success":    True,
            "timestamp":  summary["timestamp"],
            "location":   summary["location"],
            "weather":    summary["weather"],
            "solar":      summary["solar"],
            "demand":     summary["demand"],
            "grid_stress": summary["grid_stress"],
            "ai_advice":  advice,
        }

    except Exception as e:
        logger.error(f"/status error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/stress")
def get_stress_only():
    """
    Lightweight endpoint — returns just the stress score.
    Good for frequent polling from a dashboard widget.
    """
    try:
        summary = run_pipeline()
        if not summary:
            raise HTTPException(status_code=503, detail="Pipeline failed")

        gs = summary["grid_stress"]
        return {
            "score":       gs["score"],
            "level":       gs["level"],
            "color":       {"LOW": "green", "MODERATE": "yellow",
                           "HIGH": "orange", "CRITICAL": "red"}.get(gs["level"], "gray"),
            "action":      gs["battery_action"],
            "peak_score":  gs["peak_score"],
            "peak_time":   gs["peak_time"],
            "solar_kw":    summary["solar"]["output_kw"],
            "demand_kw":   summary["demand"]["current_kw"],
            "timestamp":   summary["timestamp"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/forecast")
def get_forecast():
    """
    Returns the 48hr forecast windows with stress scores.
    Used by the dashboard timeline chart.
    """
    try:
        summary = run_pipeline()
        if not summary:
            raise HTTPException(status_code=503, detail="Pipeline failed")

        windows = []
        for fw in summary.get("forecast_windows", []):
            windows.append({
                "time":      fw["time"].strftime("%Y-%m-%d %I:%M %p"),
                "stress":    fw["stress"],
                "level":     fw["level"],
                "demand_kw": fw["demand_kw"],
                "solar_kw":  fw["solar_kw"],
                "net_kw":    fw["net_kw"],
                "driver":    fw["driver"],
            })

        return {
            "location":        summary["location"],
            "generated_at":    summary["timestamp"],
            "peak_stress":     summary["grid_stress"]["peak_score"],
            "peak_time":       summary["grid_stress"]["peak_time"],
            "forecast_windows": windows,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/history")
def get_history():
    """
    Returns last 24hr of weather readings from the database.
    Shows how conditions have changed over the day.
    """
    try:
        rows = get_recent_weather(hours=24)
        stats = get_db_stats()
        return {
            "readings":    rows,
            "total_saved": stats.get("current_readings", 0),
            "last_fetch":  stats.get("last_fetch", "none"),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/advice")
def get_advice_only():
    """
    Returns just the AI advice message.
    Good for push notifications.
    """
    try:
        summary = run_pipeline()
        if not summary:
            raise HTTPException(status_code=503, detail="Pipeline failed")

        advice = get_ai_advice(summary)
        return {
            "advice":      advice,
            "stress_level": summary["grid_stress"]["level"],
            "action":      summary["grid_stress"]["battery_action"],
            "timestamp":   summary["timestamp"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))