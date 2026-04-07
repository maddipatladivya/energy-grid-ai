"""
weather_poller.py — Fetches weather data from OpenWeatherMap
Runs on a 30-minute schedule via APScheduler.

What it does:
  1. Fetches current weather (temp, clouds, wind, humidity)
  2. Fetches 48hr forecast (3-hour intervals)
  3. Parses + validates the response
  4. Returns a clean WeatherSnapshot dataclass ready for the pipeline
"""

import requests
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Optional

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import (
    OPENWEATHER_API_KEY,
    WEATHER_BASE_URL,
    ONECALL_BASE_URL,
    USE_ONE_CALL_API,
    FORECAST_COUNT,
    LOCATION,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# ─── Data Structures ──────────────────────────────────────────────────────────

@dataclass
class WeatherPoint:
    """A single weather reading at one point in time."""
    timestamp:       datetime
    temperature_c:   float          # air temperature in Celsius
    humidity_pct:    float          # relative humidity 0–100
    cloud_cover_pct: float          # cloud cover 0–100 (0=clear, 100=overcast)
    wind_speed_ms:   float          # wind speed in m/s
    weather_main:    str            # e.g. "Clear", "Clouds", "Rain"
    is_daytime:      bool           # True if between sunrise and sunset

    @property
    def solar_factor(self) -> float:
        """
        Quick estimate: how much solar irradiance reaches panels.
        0.0 = no sun (night or 100% cloud), 1.0 = full sun.
        Used downstream by solar_forecast.py for a fast estimate.
        """
        if not self.is_daytime:
            return 0.0
        return (1.0 - self.cloud_cover_pct / 100.0)


@dataclass
class WeatherSnapshot:
    """Full weather snapshot: current conditions + 48hr forecast."""
    location_name:  str
    fetched_at:     datetime
    current:        WeatherPoint
    forecast:       list[WeatherPoint] = field(default_factory=list)

    def peak_temp_next_48h(self) -> float:
        """Highest temperature in forecast window — used for demand spike detection."""
        if not self.forecast:
            return self.current.temperature_c
        return max(p.temperature_c for p in self.forecast)

    def worst_cloud_cover_next_6h(self) -> float:
        """Worst (highest) cloud cover in the next 6 hours — solar risk window."""
        next_6h = self.forecast[:2]   # 2 x 3hr intervals = 6hr
        if not next_6h:
            return self.current.cloud_cover_pct
        return max(p.cloud_cover_pct for p in next_6h)


# ─── Parser Helpers ───────────────────────────────────────────────────────────

def _parse_weather_point(data: dict, sunrise: int, sunset: int) -> WeatherPoint:
    """
    Parse a single weather dict (from /weather or /forecast list item)
    into a clean WeatherPoint.
    """
    ts = data.get("dt", 0)
    timestamp = datetime.fromtimestamp(ts, tz=timezone.utc)
    is_daytime = sunrise <= ts <= sunset

    return WeatherPoint(
        timestamp       = timestamp,
        temperature_c   = data["main"]["temp"],
        humidity_pct    = data["main"]["humidity"],
        cloud_cover_pct = data["clouds"]["all"],
        wind_speed_ms   = data["wind"]["speed"],
        weather_main    = data["weather"][0]["main"] if data.get("weather") else "Unknown",
        is_daytime      = is_daytime,
    )


def _get_sunrise_sunset(current_data: dict) -> tuple[int, int]:
    """Extract sunrise/sunset Unix timestamps from current weather response."""
    sys_info = current_data.get("sys", {})
    # fallback: assume 6am–6pm in seconds if missing
    dt = current_data.get("dt", 0)
    sunrise = sys_info.get("sunrise", dt - 21600)
    sunset  = sys_info.get("sunset",  dt + 21600)
    return sunrise, sunset


# ─── API Calls ────────────────────────────────────────────────────────────────

def fetch_current_weather() -> Optional[dict]:
    """
    GET /data/2.5/weather — current conditions.
    Returns raw JSON dict or None on failure.
    """
    url = f"{WEATHER_BASE_URL}/weather"
    params = {
        "lat":   LOCATION["lat"],
        "lon":   LOCATION["lon"],
        "appid": OPENWEATHER_API_KEY,
        "units": "metric",
    }
    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
        logger.info(f"Current weather fetched for {LOCATION['name']}")
        return response.json()
    except requests.exceptions.HTTPError as e:
        if response.status_code == 401:
            logger.error("Invalid API key. Check OPENWEATHER_API_KEY in your .env file.")
        elif response.status_code == 429:
            logger.warning("Rate limit hit. Backing off.")
        else:
            logger.error(f"HTTP error fetching current weather: {e}")
        return None
    except requests.exceptions.ConnectionError:
        logger.error("Network error. Check internet connection.")
        return None
    except requests.exceptions.Timeout:
        logger.error("Request timed out after 10s.")
        return None


def fetch_forecast() -> Optional[dict]:
    """
    GET /data/2.5/forecast — 3-hour intervals, up to 48 hours ahead.
    Returns raw JSON dict or None on failure.
    """
    url = f"{WEATHER_BASE_URL}/forecast"
    params = {
        "lat":   LOCATION["lat"],
        "lon":   LOCATION["lon"],
        "appid": OPENWEATHER_API_KEY,
        "units": "metric",
        "cnt":   FORECAST_COUNT,
    }
    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
        logger.info(f"48hr forecast fetched ({FORECAST_COUNT} points)")
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error fetching forecast: {e}")
        return None


def fetch_onecall_v3() -> Optional[dict]:
    """
    GET /data/3.0/onecall — One Call API 3.0 (free tier, card required).
    Returns current + 48hr hourly forecast in a single call.
    Only used when USE_ONE_CALL_API = True in settings.
    """
    params = {
        "lat":     LOCATION["lat"],
        "lon":     LOCATION["lon"],
        "appid":   OPENWEATHER_API_KEY,
        "units":   "metric",
        "exclude": "minutely,daily,alerts",  # we only need current + hourly
    }
    try:
        response = requests.get(ONECALL_BASE_URL, params=params, timeout=10)
        response.raise_for_status()
        logger.info("One Call API 3.0 data fetched")
        return response.json()
    except requests.exceptions.HTTPError as e:
        if response.status_code == 401:
            logger.error("One Call API 3.0: Invalid key or subscription not activated yet.")
            logger.error("Go to home.openweathermap.org/subscriptions to activate free tier.")
        else:
            logger.error(f"One Call API 3.0 error: {e}")
        return None
    except requests.exceptions.RequestException as e:
        logger.error(f"Network error on One Call API: {e}")
        return None


def _build_snapshot_from_onecall(data: dict) -> Optional["WeatherSnapshot"]:
    """Parse One Call API 3.0 response into a WeatherSnapshot."""
    current_raw = data.get("current", {})
    sunrise = current_raw.get("sunrise", 0)
    sunset  = current_raw.get("sunset",  0)

    current_point = WeatherPoint(
        timestamp       = datetime.fromtimestamp(current_raw["dt"], tz=timezone.utc),
        temperature_c   = current_raw["temp"],
        humidity_pct    = current_raw["humidity"],
        cloud_cover_pct = current_raw["clouds"],
        wind_speed_ms   = current_raw["wind_speed"],
        weather_main    = current_raw["weather"][0]["main"] if current_raw.get("weather") else "Unknown",
        is_daytime      = sunrise <= current_raw["dt"] <= sunset,
    )

    forecast_points = []
    for item in data.get("hourly", [])[:FORECAST_COUNT]:
        forecast_points.append(WeatherPoint(
            timestamp       = datetime.fromtimestamp(item["dt"], tz=timezone.utc),
            temperature_c   = item["temp"],
            humidity_pct    = item["humidity"],
            cloud_cover_pct = item["clouds"],
            wind_speed_ms   = item["wind_speed"],
            weather_main    = item["weather"][0]["main"] if item.get("weather") else "Unknown",
            is_daytime      = sunrise <= item["dt"] <= sunset,
        ))

    return WeatherSnapshot(
        location_name = LOCATION["name"],
        fetched_at    = datetime.now(tz=timezone.utc),
        current       = current_point,
        forecast      = forecast_points,
    )


# ─── Main Entry Point ─────────────────────────────────────────────────────────

def poll_weather() -> Optional[WeatherSnapshot]:
    """
    Main function called by the scheduler every 30 minutes.
    Automatically uses One Call API 3.0 if USE_ONE_CALL_API=True in settings,
    otherwise falls back to free v2.5 endpoints (no card required).
    """
    logger.info("─── Weather poll started ───")

    # ── Path A: One Call API 3.0 (single call, richer data) ──────────────────
    if USE_ONE_CALL_API:
        logger.info("Using One Call API 3.0")
        data = fetch_onecall_v3()
        if data is None:
            logger.error("One Call API failed. Falling back to v2.5.")
        else:
            snapshot = _build_snapshot_from_onecall(data)
            if snapshot:
                _log_snapshot(snapshot)
                return snapshot

    # ── Path B: Free v2.5 endpoints (no card required) ───────────────────────
    logger.info("Using free v2.5 API endpoints")
    current_data = fetch_current_weather()
    if current_data is None:
        logger.error("Skipping this poll cycle — current weather unavailable.")
        return None

    sunrise, sunset = _get_sunrise_sunset(current_data)
    current_point   = _parse_weather_point(current_data, sunrise, sunset)

    forecast_data   = fetch_forecast()
    forecast_points = []
    if forecast_data:
        for item in forecast_data.get("list", []):
            forecast_points.append(_parse_weather_point(item, sunrise, sunset))

    snapshot = WeatherSnapshot(
        location_name = LOCATION["name"],
        fetched_at    = datetime.now(tz=timezone.utc),
        current       = current_point,
        forecast      = forecast_points,
    )
    _log_snapshot(snapshot)
    return snapshot


def _log_snapshot(snapshot: WeatherSnapshot):
    """Shared logging for both API paths."""
    c = snapshot.current
    logger.info(
        f"Location: {snapshot.location_name} | "
        f"Temp: {c.temperature_c:.1f}°C | "
        f"Cloud: {c.cloud_cover_pct:.0f}% | "
        f"Solar factor: {c.solar_factor:.2f} | "
        f"Daytime: {c.is_daytime} | "
        f"Forecast points: {len(snapshot.forecast)}"
    )
    logger.info(f"Peak temp next 48h: {snapshot.peak_temp_next_48h():.1f}°C")
    logger.info(f"Worst cloud cover next 6h: {snapshot.worst_cloud_cover_next_6h():.0f}%")


# ─── Scheduler Setup ──────────────────────────────────────────────────────────

def start_scheduler():
    """
    Starts the APScheduler background scheduler.
    Calls poll_weather() every 30 minutes automatically.
    Call this once from main.py or api/main.py.
    """
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
    scheduler.add_job(
        func=poll_weather,
        trigger="interval",
        minutes=30,
        id="weather_poll",
        name="Weather + Solar Poll",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("Scheduler started — polling every 30 minutes.")
    return scheduler


# ─── Quick Test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    """
    Run directly to test your API key and location:
        python data/weather_poller.py
    """
    print("\n=== Testing Weather Poller ===\n")
    snapshot = poll_weather()

    if snapshot:
        print(f"\n✅ Success! Got weather for: {snapshot.location_name}")
        print(f"   Temperature  : {snapshot.current.temperature_c:.1f}°C")
        print(f"   Humidity     : {snapshot.current.humidity_pct:.0f}%")
        print(f"   Cloud cover  : {snapshot.current.cloud_cover_pct:.0f}%")
        print(f"   Wind speed   : {snapshot.current.wind_speed_ms:.1f} m/s")
        print(f"   Weather      : {snapshot.current.weather_main}")
        print(f"   Is daytime   : {snapshot.current.is_daytime}")
        print(f"   Solar factor : {snapshot.current.solar_factor:.2f}  (0=no sun, 1=full sun)")
        print(f"   Forecast pts : {len(snapshot.forecast)}")
        print(f"\n   48hr summary:")
        print(f"   Peak temp       : {snapshot.peak_temp_next_48h():.1f}°C")
        print(f"   Worst cloud/6h  : {snapshot.worst_cloud_cover_next_6h():.0f}%")
        print(f"\n   First 3 forecast points:")
        for i, pt in enumerate(snapshot.forecast[:3]):
            print(f"   [{i+1}] {pt.timestamp.strftime('%Y-%m-%d %H:%M UTC')} | "
                  f"{pt.temperature_c:.1f}°C | Cloud: {pt.cloud_cover_pct:.0f}% | "
                  f"Solar: {pt.solar_factor:.2f}")
    else:
        print("❌ Failed — check your API key in .env")