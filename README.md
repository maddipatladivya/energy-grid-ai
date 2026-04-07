cat > README.md << 'EOF'
# Energy Grid AI

Real-time solar + demand forecasting with AI advisor for New Paltz, NY.

## What it does
- Fetches live weather from OpenWeatherMap every 30 min
- Computes solar panel output using PVLib
- Estimates grid demand using temperature + time-of-day model
- Calculates grid stress score (0-10)
- Generates plain English advice via Groq AI (free)
- Exposes everything as a REST API via FastAPI

## Stack
- Python, FastAPI, PVLib, XGBoost, SQLite
- Groq AI (free LLM), OpenWeatherMap API

## Setup
```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add your API keys to .env
uvicorn api.main:app --reload --port 8000
```

## API Endpoints
- `GET /`         — health check
- `GET /status`   — full pipeline + AI advice
- `GET /stress`   — stress score only
- `GET /forecast` — 48hr forecast
- `GET /history`  — DB readings
- `GET /docs`     — auto-generated docs

## Architecture