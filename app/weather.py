
"""Open-Meteo client with caching and rate-limit fallback."""

import time
import asyncio
import httpx

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
REVERSE_URL = "https://api.bigdatacloud.net/data/reverse-geocode-client"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

# Cache settings
CACHE_TTL = 1800          # 30 minutes
STALE_CACHE_TTL = 21600   # 6 hours

_forecast_cache = {}
_air_cache = {}

_forecast_locks = {}
_air_locks = {}


WMO = {
    0: "Clear sky", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Violent showers",
    85: "Snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}


def label_for(code: int) -> str:
    return WMO.get(code, "Unknown")


def get_lock(lock_dict, key):
    if key not in lock_dict:
        lock_dict[key] = asyncio.Lock()
    return lock_dict[key]


async def search_places(query: str, count: int = 5) -> list[dict]:
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(
            GEO_URL,
            params={"name": query, "count": count, "language": "en"}
        )
        r.raise_for_status()

    results = r.json().get("results", [])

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


async def fetch_forecast(lat, lon, units):
    imperial = units == "imperial"

    params = {
        "latitude": lat,
        "longitude": lon,
        "current": (
            "temperature_2m,apparent_temperature,relative_humidity_2m,"
            "weather_code,wind_speed_10m,wind_direction_10m,is_day"
        ),
        "hourly": "temperature_2m,precipitation_probability",
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,sunrise,sunset"
        ),
        "timezone": "auto",
        "forecast_days": 7,
        "temperature_unit": "fahrenheit" if imperial else "celsius",
        "wind_speed_unit": "mph" if imperial else "kmh",
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(FORECAST_URL, params=params)
        response.raise_for_status()

    raw = response.json()
    cur = raw["current"]

    start_hour = cur["time"][:13] + ":00"
    times = raw["hourly"]["time"]

    start = next(
        (i for i, t in enumerate(times) if t >= start_hour), 0
    )

    hourly = [
        {
            "time": times[i],
            "temp": raw["hourly"]["temperature_2m"][i],
            "precip": raw["hourly"]["precipitation_probability"][i] or 0,
        }
        for i in range(start, min(start + 24, len(times)))
    ]

    d = raw["daily"]

    daily = [
        {
            "date": d["time"][i],
            "code": d["weather_code"][i],
            "label": label_for(d["weather_code"][i]),
            "max": d["temperature_2m_max"][i],
            "min": d["temperature_2m_min"][i],
            "precip": d["precipitation_probability_max"][i] or 0,
        }
        for i in range(len(d["time"]))
    ]

    return {
        "units": {
            "temp": "°F" if imperial else "°C",
            "wind": "mph" if imperial else "km/h",
        },
        "current": {
            "temp": cur["temperature_2m"],
            "feels": cur["apparent_temperature"],
            "humidity": cur["relative_humidity_2m"],
            "wind": cur["wind_speed_10m"],
            "wind_dir": cur.get("wind_direction_10m") or 0,
            "code": cur["weather_code"],
            "label": label_for(cur["weather_code"]),
            "is_day": bool(cur["is_day"]),
            "time": cur["time"],
        },
        "hourly": hourly,
        "daily": daily,
        "sun": {
            "sunrise": d["sunrise"][0],
            "sunset": d["sunset"][0],
        },
    }



async def get_forecast(lat: float, lon: float, name: str, units: str = "metric") -> dict:
    """Fetch weather forecast from WeatherAPI.com."""
    import os
    from datetime import datetime

    key = (round(lat, 3), round(lon, 3), units)
    hit = _cache.get(key)

    if hit and time.time() - hit[0] < CACHE_TTL:
        return {**hit[1], "location": {"name": name}}

    api_key = os.getenv("WEATHERAPI_KEY")
    if not api_key:
        raise RuntimeError("WEATHERAPI_KEY is missing in environment variables.")

    url = "https://api.weatherapi.com/v1/forecast.json"
    params = {
        "key": api_key,
        "q": f"{lat},{lon}",
        "days": 3,
        "aqi": "no",
        "alerts": "no",
    }

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()

        raw = response.json()
        cur = raw["current"]
        forecast_days = raw["forecast"]["forecastday"]

        def weather_code(condition):
            text = condition.get("text", "").lower()

            if "thunder" in text or "storm" in text:
                return 95
            if "snow" in text or "sleet" in text or "ice" in text:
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
                "code": weather_code(condition),
                "label": condition["text"],
                "max": info["maxtemp_f" if imperial else "maxtemp_c"],
                "min": info["mintemp_f" if imperial else "mintemp_c"],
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
                "code": weather_code(cur["condition"]),
                "label": cur["condition"]["text"],
                "is_day": bool(cur["is_day"]),
                "time": cur["last_updated"],
            },
            "hourly": hourly,
            "daily": daily,
            "sun": {
                "sunrise": sun_time(first_day["date"], astro["sunrise"]),
                "sunset": sun_time(first_day["date"], astro["sunset"]),
            },
        }

        _cache[key] = (time.time(), data)
        return {**data, "location": {"name": name}}

    except httpx.HTTPError:
        if hit:
            print("[FORECAST] Using cached weather after API error.")
            return {**hit[1], "location": {"name": name}}
        raise



async def reverse_geocode(lat: float, lon: float) -> dict:
    """Get city name from coordinates."""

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
    """Get AQI with caching and stale-data fallback."""

    key = (round(lat, 3), round(lon, 3))
    now = time.time()

    cached = _air_cache.get(key)

    if cached and now - cached["time"] < CACHE_TTL:
        return cached["data"]

    lock = get_lock(_air_locks, key)

    async with lock:
        cached = _air_cache.get(key)
        now = time.time()

        if cached and now - cached["time"] < CACHE_TTL:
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
                print("[AQI] Serving previously cached AQI data")
                return cached["data"]

            return {
                "available": False,
                "message": "Air quality service is temporarily unavailable.",
            }
