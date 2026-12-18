# WeatherGPT (Python edition)

A Python re-build of WeatherGPT:
location-based forecast from Open-Meteo, a Groq-written summary, and a Chart.js
visualisation. Angular + Django became FastAPI + a single HTML page.

##Live demo: https://weather-gpt-peach-delta.vercel.app/

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # optional: add an API key for AI summaries
uvicorn app.main:app --reload
```

Open http://localhost:8000

## Layout
```
app/main.py       routes: /, /api/search, /api/forecast, /api/summary
app/weather.py    Open-Meteo geocoding + forecast, normalised
app/summary.py    AI summary with a no-key fallback
templates/        index.html
static/           style.css, app.js
```
