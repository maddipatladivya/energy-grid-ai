"""
store.py — Time-series storage for Energy Grid AI
Saves every weather snapshot + forecast to SQLite.
SQLite now, InfluxDB later — same interface either way.
"""

import sqlite3
import os
import logging
from datetime import datetime, timezone
from dataclasses import dataclass

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import DB_PATH

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# ─── Database Setup ───────────────────────────────────────────────────────────

def init_db():
    """
    Creates the database and all tables if they don't exist.
    Safe to call multiple times — won't overwrite existing data.
    Call once at app startup.
    """
    # Make sure the data/ directory exists
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Table 1: current weather readings (one row per poll cycle)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS weather_current (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            fetched_at      TEXT NOT NULL,
            location        TEXT NOT NULL,
            temperature_c   REAL NOT NULL,
            humidity_pct    REAL NOT NULL,
            cloud_cover_pct REAL NOT NULL,
            wind_speed_ms   REAL NOT NULL,
            weather_main    TEXT NOT NULL,
            is_daytime      INTEGER NOT NULL,
            solar_factor    REAL NOT NULL
        )
    """)

    # Table 2: forecast points (16 rows per poll cycle = 48hr lookahead)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS weather_forecast (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            fetched_at      TEXT NOT NULL,
            forecast_time   TEXT NOT NULL,
            location        TEXT NOT NULL,
            temperature_c   REAL NOT NULL,
            humidity_pct    REAL NOT NULL,
            cloud_cover_pct REAL NOT NULL,
            wind_speed_ms   REAL NOT NULL,
            weather_main    TEXT NOT NULL,
            is_daytime      INTEGER NOT NULL,
            solar_factor    REAL NOT NULL
        )
    """)

    # Table 3: grid stress scores (computed after each poll)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS grid_stress (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            recorded_at     TEXT NOT NULL,
            stress_score    REAL NOT NULL,
            stress_level    TEXT NOT NULL,
            solar_output_kw REAL,
            demand_kw       REAL,
            notes           TEXT
        )
    """)

    conn.commit()
    conn.close()
    logger.info(f"Database initialized at: {DB_PATH}")


# ─── Save Functions ───────────────────────────────────────────────────────────

def save_weather_snapshot(snapshot) -> bool:
    """
    Saves a full WeatherSnapshot (current + all forecast points) to SQLite.
    Called automatically after every poll_weather() call.
    Returns True on success, False on failure.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        fetched_at = snapshot.fetched_at.isoformat()

        # Save current conditions
        c = snapshot.current
        cursor.execute("""
            INSERT INTO weather_current
            (fetched_at, location, temperature_c, humidity_pct,
             cloud_cover_pct, wind_speed_ms, weather_main, is_daytime, solar_factor)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            fetched_at,
            snapshot.location_name,
            c.temperature_c,
            c.humidity_pct,
            c.cloud_cover_pct,
            c.wind_speed_ms,
            c.weather_main,
            int(c.is_daytime),
            c.solar_factor,
        ))

        # Save all forecast points
        for point in snapshot.forecast:
            cursor.execute("""
                INSERT INTO weather_forecast
                (fetched_at, forecast_time, location, temperature_c, humidity_pct,
                 cloud_cover_pct, wind_speed_ms, weather_main, is_daytime, solar_factor)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                fetched_at,
                point.timestamp.isoformat(),
                snapshot.location_name,
                point.temperature_c,
                point.humidity_pct,
                point.cloud_cover_pct,
                point.wind_speed_ms,
                point.weather_main,
                int(point.is_daytime),
                point.solar_factor,
            ))

        conn.commit()
        conn.close()
        logger.info(
            f"Saved snapshot to DB — "
            f"1 current + {len(snapshot.forecast)} forecast points"
        )
        return True

    except sqlite3.Error as e:
        logger.error(f"Database error saving snapshot: {e}")
        return False


def save_grid_stress(stress_score: float, stress_level: str,
                     solar_output_kw: float = None,
                     demand_kw: float = None,
                     notes: str = None) -> bool:
    """
    Saves a grid stress score to the database.
    Called after every stress calculation.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO grid_stress
            (recorded_at, stress_score, stress_level, solar_output_kw, demand_kw, notes)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            datetime.now(timezone.utc).isoformat(),
            stress_score,
            stress_level,
            solar_output_kw,
            demand_kw,
            notes,
        ))
        conn.commit()
        conn.close()
        logger.info(f"Grid stress saved: {stress_score:.1f} ({stress_level})")
        return True

    except sqlite3.Error as e:
        logger.error(f"Database error saving stress score: {e}")
        return False


# ─── Query Functions ──────────────────────────────────────────────────────────

def get_recent_weather(hours: int = 24) -> list[dict]:
    """
    Returns the last N hours of current weather readings.
    Used by the ML model for short-term pattern detection.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM weather_current
            ORDER BY fetched_at DESC
            LIMIT ?
        """, (hours * 2,))   # 2 readings per hour (every 30 min)
        rows = [dict(row) for row in cursor.fetchall()]
        conn.close()
        return rows
    except sqlite3.Error as e:
        logger.error(f"Error querying recent weather: {e}")
        return []


def get_db_stats() -> dict:
    """
    Returns a summary of what's currently in the database.
    Useful for debugging and monitoring.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM weather_current")
        current_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM weather_forecast")
        forecast_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM grid_stress")
        stress_count = cursor.fetchone()[0]

        cursor.execute("SELECT MAX(fetched_at) FROM weather_current")
        last_fetch = cursor.fetchone()[0]

        conn.close()
        return {
            "current_readings":   current_count,
            "forecast_points":    forecast_count,
            "stress_scores":      stress_count,
            "last_fetch":         last_fetch,
            "db_path":            DB_PATH,
        }
    except sqlite3.Error as e:
        logger.error(f"Error getting DB stats: {e}")
        return {}


# ─── Quick Test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n=== Testing Storage Layer ===\n")

    # 1. Init DB
    init_db()

    # 2. Pull a live weather snapshot and save it
    from data.weather_poller import poll_weather
    snapshot = poll_weather()

    if snapshot:
        success = save_weather_snapshot(snapshot)
        if success:
            print("\n✅ Snapshot saved to database!")
            stats = get_db_stats()
            print(f"\n   Database: {stats['db_path']}")
            print(f"   Current readings : {stats['current_readings']}")
            print(f"   Forecast points  : {stats['forecast_points']}")
            print(f"   Last fetch       : {stats['last_fetch']}")

            print("\n   Last 3 weather readings from DB:")
            recent = get_recent_weather(hours=2)
            for row in recent[:3]:
                print(f"   {row['fetched_at']} | "
                      f"{row['temperature_c']}°C | "
                      f"Cloud: {row['cloud_cover_pct']}% | "
                      f"Solar: {row['solar_factor']:.2f}")