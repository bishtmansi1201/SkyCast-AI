
"""Weather API client with caching and fallback."""

import os
import time
import asyncio
import httpx
from datetime import datetime

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
REVERSE_URL = "https://api.bigdatacloud.net/data/reverse-geocode-client"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_URL = "https://api.weatherapi.com/v1/forecast.json"

CACHE_TTL = 1800
STALE_CACHE_TTL = 21600

_forecast_cache = {}
_air_cache = {}
_forecast_locks = {}
_air_locks = {}

WMO = {
    0: "Clear sky", 1: "Mostly clear", 2: "Partly cloudy",
    3: "Overcast", 45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains", 80: "Light showers", 81: "Showers",
    82: "Violent showers", 85: "Snow showers",
    86: "Heavy snow showers", 95: "Thunderstorm",
    96: "Thunderstorm with hail", 99: "Thunderstorm with hail",
}


def label_for(code: int) -> str:
    return WMO.get(code, "Unknown")


def get_lock(lock_dict, key):
    if key not in lock_dict:
        lock_dict[key] = asyncio.Lock()
    return lock_dict[key]


async def search_places(query: str, count: int = 5) -> list[dict]:
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(
            GEO_URL,
            params={
                "name": query,
                "count": count,
                "language": "en",
            },
        )
        response.raise_for_status()

    results = response.json().get("results", [])

    return [
        {
            "name": p["name"],
            "region": ", ".join(
                x for x in (p.get("admin1"), p.get("country")) if x
            ),
            "lat": p["latitude"],
            "lon": p["longitude"],
        }
        for p in results
    ]


async def get_forecast(
    lat: float,
    lon: float,
    name: str,
    units: str = "metric"
) -> dict:
    """Fetch weather from WeatherAPI.com."""

    key = (round(lat, 3), round(lon, 3), units)
    now = time.time()

    hit = _forecast_cache.get(key)

    if hit and now - hit["time"] < CACHE_TTL:
        return {**hit["data"], "location": {"name": name}}

    lock = get_lock(_forecast_locks, key)

    async with lock:
        hit = _forecast_cache.get(key)
        now = time.time()

        if hit and now - hit["time"] < CACHE_TTL:
            return {**hit["data"], "location": {"name": name}}

        api_key = os.getenv("WEATHERAPI_KEY")

        if not api_key:
            raise RuntimeError(
                "WEATHERAPI_KEY is missing in Render environment variables."
            )

        params = {
            "key": api_key,
            "q": f"{lat},{lon}",
            "days": 3,
            "aqi": "no",
            "alerts": "no",
        }

        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(WEATHER_URL, params=params)
                response.raise_for_status()

            raw = response.json()
            cur = raw["current"]
            forecast_days = raw["forecast"]["forecastday"]

            def get_code(condition):
                text = condition.get("text", "").lower()

                if "thunder" in text or "storm" in text:
                    return 95
                if any(x in text for x in ("snow", "sleet", "ice")):
                    return 71
                if any(x in text for x in ("rain", "drizzle", "shower")):
                    return 61
                if any(x in text for x in ("fog", "mist")):
                    return 45
                if "overcast" in text:
                    return 3
                if "cloud" in text:
                    return 2
                if "clear" in text or "sunny" in text:
                    return 0
                return 1

            imperial = units == "imperial"

            temp_unit = "temp_f" if imperial else "temp_c"
            feels_unit = "feelslike_f" if imperial else "feelslike_c"
            wind_unit = "wind_mph" if imperial else "wind_kph"

            now_epoch = cur["last_updated_epoch"]

            all_hours = [
                hour
                for day in forecast_days
                for hour in day["hour"]
            ]

            future_hours = [
                hour for hour in all_hours
                if hour["time_epoch"] >= now_epoch
            ][:24]

            hourly = [
                {
                    "time": hour["time"],
                    "temp": hour[temp_unit],
                    "precip": hour.get("chance_of_rain", 0) or 0,
                }
                for hour in future_hours
            ]

            daily = []

            for day in forecast_days:
                info = day["day"]
                condition = info["condition"]

                daily.append({
                    "date": day["date"],
                    "code": get_code(condition),
                    "label": condition["text"],
                    "max": info[
                        "maxtemp_f" if imperial else "maxtemp_c"
                    ],
                    "min": info[
                        "mintemp_f" if imperial else "mintemp_c"
                    ],
                    "precip": info.get("daily_chance_of_rain", 0) or 0,
                })

            def sun_time(date, value):
                parsed = datetime.strptime(value, "%I:%M %p")
                return f"{date}T{parsed.strftime('%H:%M:%S')}"

            first_day = forecast_days[0]
            astro = first_day["astro"]

            data = {
                "units": {
                    "temp": "°F" if imperial else "°C",
                    "wind": "mph" if imperial else "km/h",
                },
                "current": {
                    "temp": cur[temp_unit],
                    "feels": cur[feels_unit],
                    "humidity": cur["humidity"],
                    "wind": cur[wind_unit],
                    "wind_dir": cur.get("wind_degree", 0),
                    "code": get_code(cur["condition"]),
                    "label": cur["condition"]["text"],
                    "is_day": bool(cur["is_day"]),
                    "time": cur["last_updated"],
                },
                "hourly": hourly,
                "daily": daily,
                "sun": {
                    "sunrise": sun_time(
                        first_day["date"], astro["sunrise"]
                    ),
                    "sunset": sun_time(
                        first_day["date"], astro["sunset"]
                    ),
                },
            }

            _forecast_cache[key] = {
                "time": time.time(),
                "data": data,
            }

            return {**data, "location": {"name": name}}

        except httpx.HTTPError as e:
            print(f"[FORECAST] WeatherAPI error: {e}")

            if hit and time.time() - hit["time"] < STALE_CACHE_TTL:
                print("[FORECAST] Returning cached weather.")
                return {**hit["data"], "location": {"name": name}}

            raise


async def reverse_geocode(lat: float, lon: float) -> dict:
    """Convert coordinates to a city name."""

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(
                REVERSE_URL,
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "localityLanguage": "en",
                },
            )
            response.raise_for_status()

        data = response.json()
        state = data.get("principalSubdivision") or ""
        name = data.get("city") or data.get("locality") or state

        if name:
            region = ", ".join(
                x for x in (
                    state if state != name else "",
                    data.get("countryName"),
                ) if x
            )
            return {"name": name, "region": region}

    except Exception as e:
        print(f"[reverse] failed: {e}")

    return {"name": "Your location", "region": ""}


async def get_air_quality(lat: float, lon: float) -> dict:
    """Fetch AQI from Open-Meteo with caching."""

    key = (round(lat, 3), round(lon, 3))
    now = time.time()

    cached = _air_cache.get(key)

    if cached and now - cached["time"] < CACHE_TTL:
        return cached["data"]

    lock = get_lock(_air_locks, key)

    async with lock:
        cached = _air_cache.get(key)

        if cached and time.time() - cached["time"] < CACHE_TTL:
            return cached["data"]

        try:
            params = {
                "latitude": lat,
                "longitude": lon,
                "current": "us_aqi,european_aqi,pm2_5,pm10",
                "timezone": "auto",
            }

            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(AIR_URL, params=params)
                response.raise_for_status()

            current = response.json().get("current", {})
            aqi = current.get("us_aqi")

            if aqi is None:
                return {
                    "available": False,
                    "message": "Air quality data is unavailable.",
                }

            if aqi <= 50:
                status = "Good"
            elif aqi <= 100:
                status = "Moderate"
            elif aqi <= 150:
                status = "Unhealthy for Sensitive Groups"
            elif aqi <= 200:
                status = "Unhealthy"
            elif aqi <= 300:
                status = "Very Unhealthy"
            else:
                status = "Hazardous"

            data = {
                "available": True,
                "us_aqi": aqi,
                "european_aqi": current.get("european_aqi"),
                "pm2_5": current.get("pm2_5"),
                "pm10": current.get("pm10"),
                "status": status,
            }

            _air_cache[key] = {
                "time": time.time(),
                "data": data,
            }

            return data

        except httpx.HTTPError as e:
            print(f"[AQI] API error: {e}")

            if cached and time.time() - cached["time"] < STALE_CACHE_TTL:
                return cached["data"]

            return {
                "available": False,
                "message": "Air quality service is temporarily unavailable.",
            }
