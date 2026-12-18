
import os
import time
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent.parent

from .envload import load_env  # noqa: E402

ENV_NOTE = load_env(BASE)

from . import summary, weather  # noqa: E402

summary.ENV_NOTE = ENV_NOTE

PUBLIC = BASE / "public"

app = FastAPI(title="SkyCast-AI")


class RevalidatingStatic(StaticFiles):
    """Local development: always revalidate edited JS/CSS."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount(
    "/static",
    RevalidatingStatic(
        directory=PUBLIC / "static",
        check_dir=False
    ),
    name="static"
)

Units = Literal["metric", "imperial"]

_summaries: dict = {}
SUMMARY_TTL = 1800


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(PUBLIC / "index.html")


@app.get("/api/env-check")
async def env_check():
    """Check whether Groq API key is loaded."""
    return {
        "groq_key_loaded": bool(
            os.getenv("GROQ_API_KEY", "").strip()
        )
    }


@app.get("/api/search")
async def search(
    q: str = Query(min_length=2, max_length=100)
):
    try:
        return await weather.search_places(q)

    except httpx.HTTPError as e:
        print(f"[SEARCH] Error: {e}")
        raise HTTPException(
            status_code=502,
            detail="Location search is unavailable right now."
        )


@app.get("/api/reverse")
async def reverse(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180)
):
    return await weather.reverse_geocode(lat, lon)


@app.get("/api/forecast")
async def forecast(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    name: str = Query("Your location", max_length=100),
    units: Units = "metric"
):
    try:
        return await weather.get_forecast(
            lat, lon, name, units
        )

    except httpx.HTTPError as e:
        print(f"[FORECAST] Error: {e}")
        raise HTTPException(
            status_code=502,
            detail="Couldn't reach the weather service. Try again."
        )


@app.get("/api/air-quality")
async def air_quality(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180)
):
    """Fetch live air quality data."""

    try:
        result = await weather.get_air_quality(lat, lon)

        return result

    except httpx.HTTPError as e:
        print(f"[AQI] API request failed: {e}")

        raise HTTPException(
            status_code=502,
            detail="Air quality service is unavailable."
        )

    except Exception as e:
        import traceback
        traceback.print_exc()

        raise HTTPException(
            status_code=500,
            detail="Unable to fetch air quality data."
        )


@app.get("/api/summary")
async def get_summary(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    name: str = Query("Your location", max_length=100),
    units: Units = "metric"
):
    key = (
        round(lat, 2),
        round(lon, 2),
        units
    )

    hit = _summaries.get(key)

    if hit and time.time() - hit[0] < SUMMARY_TTL:
        return hit[1]

    try:
        data = await weather.get_forecast(
            lat, lon, name, units
        )

    except httpx.HTTPError as e:
        print(f"[SUMMARY] Forecast error: {e}")
        raise HTTPException(
            status_code=502,
            detail="Couldn't reach the weather service."
        )

    result = await summary.summarize(data)

    if result["source"] == "ai":
        if len(_summaries) > 500:
            _summaries.clear()

        _summaries[key] = (
            time.time(),
            result
        )

    return result
