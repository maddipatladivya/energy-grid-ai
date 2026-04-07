import os
from dotenv import load_dotenv

load_dotenv()

OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "your_key_here")
ANTHROPIC_API_KEY   = os.getenv("ANTHROPIC_API_KEY",   "your_key_here")

LOCATION = {
    "name":     "New Paltz, NY",
    "lat":      41.7473,
    "lon":     -74.0860,
    "timezone": "America/New_York",
    "altitude": 79,
}

SOLAR_SYSTEM = {
    "capacity_kw":      5.0,
    "panel_efficiency": 0.20,
    "tilt_deg":         37,
    "azimuth_deg":      180,
    "inverter_eff":     0.96,
}

BATTERY = {
    "capacity_kwh":  10.0,
    "min_soc":        0.20,
    "max_soc":        0.90,
    "charge_rate_kw": 3.3,
}

POLL_INTERVAL_MINUTES = 1440 

WEATHER_BASE_URL  = "https://api.openweathermap.org/data/2.5"
FORECAST_COUNT    = 8
ONECALL_BASE_URL  = "https://api.openweathermap.org/data/3.0/onecall"
USE_ONE_CALL_API  = False

STRESS_THRESHOLDS = {
    "low":      3.0,
    "moderate": 6.0,
    "high":     8.0,
    "critical": 10.0,
}

DB_PATH = "data/energy_grid.db"
