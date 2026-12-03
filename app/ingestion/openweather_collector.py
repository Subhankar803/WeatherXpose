"""
OpenWeatherMap API Collector.
Fetches real-time temperature, precipitation, humidity, pressure, and wind speeds.
"""
import requests
import logging
from typing import Dict, Any, Tuple, Optional

from app.config import settings
from app.ml.trained_model import CITY_COORDS
from app.utils.geo_utils import INDIAN_CITIES_GEO
from app.services.cache_service import get_cached_telemetry, set_cached_telemetry

logger = logging.getLogger(__name__)


WMO_CONDITION_MAP = {
    0: "Clear Sky", 1: "Mainly Clear", 2: "Partly Cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing Rime Fog",
    51: "Light Drizzle", 53: "Moderate Drizzle", 55: "Dense Drizzle",
    61: "Slight Rain", 63: "Moderate Rain", 65: "Heavy Rain",
    71: "Light Snow", 73: "Moderate Snow", 75: "Heavy Snow",
    80: "Rain Showers", 81: "Moderate Rain Showers", 82: "Violent Rain Showers",
    95: "Thunderstorm", 96: "Thunderstorm With Hail", 99: "Severe Thunderstorm",
}


def _owm_id_to_wmo(owm_id: int) -> int:
    if 200 <= owm_id < 300:
        return 95
    if 300 <= owm_id < 400:
        return 53
    if 500 <= owm_id < 600:
        return 63 if owm_id >= 501 else 61
    if 600 <= owm_id < 700:
        return 73
    if 700 <= owm_id < 800:
        return 45
    if owm_id == 800:
        return 0
    if owm_id in (801, 802):
        return 2
    return 3


def _resolve_city_coordinates(city: str) -> Tuple[float, float, bool]:
    """Resolves any Indian city/town to (lat, lon, is_exact)."""
    city_title = city.strip().title()
    coords = CITY_COORDS.get(city_title)
    if coords:
        return float(coords[0]), float(coords[1]), True
    if city_title in INDIAN_CITIES_GEO:
        c = INDIAN_CITIES_GEO[city_title].get("coords")
        if c:
            return float(c[0]), float(c[1]), True

    geo_key = f"geocode_in:{city.lower().strip()}"
    cached_geo = get_cached_telemetry(geo_key)
    if isinstance(cached_geo, dict) and "lat" in cached_geo and "lon" in cached_geo:
        return float(cached_geo["lat"]), float(cached_geo["lon"]), True

    try:
        r = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city.strip(), "count": 3, "countryCode": "IN"},
            timeout=5,
        )
        if r.status_code == 200:
            results = r.json().get("results") or []
            if results:
                lat_g = float(results[0]["latitude"])
                lon_g = float(results[0]["longitude"])
                set_cached_telemetry(geo_key, {"lat": lat_g, "lon": lon_g}, ttl_seconds=86400)
                return lat_g, lon_g, True
    except Exception as e:
        logger.debug(f"Open-Meteo geocoding note for '{city}': {e}")

    return 20.5937, 78.9629, False


def _fetch_open_meteo_current(city: str, lat: float, lon: float) -> Optional[Dict[str, Any]]:
    """Fetches real-time meteorological measurements from Open-Meteo (free, no API key required)."""
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,rain,weather_code,surface_pressure,wind_speed_10m,visibility",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
                "timezone": "Asia/Kolkata",
                "forecast_days": 1,
            },
            timeout=6,
        )
        if r.status_code != 200:
            return None
        payload = r.json()
        cur = payload.get("current", {})
        daily = payload.get("daily", {})
        temp = float(cur.get("temperature_2m", 28.0))
        feels_like = float(cur.get("apparent_temperature", temp))
        humidity = float(cur.get("relative_humidity_2m", 65.0))
        pressure = float(cur.get("surface_pressure", 1012.0))
        wind_kmh = float(cur.get("wind_speed_10m", 10.0))
        precip_mm = float(cur.get("precipitation", cur.get("rain", 0.0)) or 0.0)
        wmo = int(cur.get("weather_code", 2))
        vis_m = cur.get("visibility")
        vis_km = round(float(vis_m) / 1000.0, 1) if vis_m is not None else 8.0
        desc = WMO_CONDITION_MAP.get(wmo, "Partly Cloudy")

        temp_max = float((daily.get("temperature_2m_max") or [temp + 3.0])[0])
        temp_min = float((daily.get("temperature_2m_min") or [temp - 3.0])[0])
        daily_rain = float((daily.get("precipitation_sum") or [precip_mm])[0] or 0.0)

        return {
            "city": city,
            "latitude": lat,
            "longitude": lon,
            "temperature": round(temp, 1),
            "max_temperature": round(temp_max, 1),
            "min_temperature": round(temp_min, 1),
            "rainfall": round(precip_mm, 1),
            "max_rainfall": round(max(precip_mm * 2.0, daily_rain), 1),
            "min_rainfall": 0.0,
            "feels_like": round(feels_like, 1),
            "apparent_temperature": round(feels_like, 1),
            "humidity": round(humidity, 1),
            "pressure": round(pressure, 1),
            "wind_speed_kmh": round(wind_kmh, 1),
            "precipitation_mm": round(precip_mm, 2),
            "visibility_km": vis_km,
            "weather_code": wmo,
            "condition": desc,
            "description": desc,
            "source": "Open-Meteo Live Telemetry",
        }
    except Exception as e:
        logger.warning(f"Open-Meteo live fallback failed for {city}: {e}")
        return None


def get_city_current_weather(city: str) -> Dict[str, Any]:
    """
    Fetches real-time weather telemetry for a city from OpenWeatherMap or Open-Meteo Live Telemetry.
    Caches live result for 15 minutes to prevent API hammering and score fluctuation.
    """
    city_clean = city.lower().strip()
    cache_key = f"openweather:{city_clean}"
    cached = get_cached_telemetry(cache_key)
    if cached is not None and isinstance(cached, dict) and cached.get("source") in ("OpenWeatherMap Live API", "Open-Meteo Live Telemetry"):
        return cached

    lat, lon, has_exact_coords = _resolve_city_coordinates(city)
    api_key = settings.openweather_api_key

    if api_key:
        try:
            url = "https://api.openweathermap.org/data/2.5/weather"
            if has_exact_coords:
                params = {"lat": lat, "lon": lon, "appid": api_key, "units": "metric"}
            else:
                params = {"q": f"{city.strip()},IN", "appid": api_key, "units": "metric"}
            r = requests.get(url, params=params, timeout=6)
            if r.status_code != 200 and not has_exact_coords:
                params = {"lat": lat, "lon": lon, "appid": api_key, "units": "metric"}
                r = requests.get(url, params=params, timeout=6)
            if r.status_code == 200:
                data = r.json()
                coord_obj = data.get("coord", {})
                if coord_obj.get("lat") is not None and coord_obj.get("lon") is not None:
                    lat = float(coord_obj["lat"])
                    lon = float(coord_obj["lon"])
                temp = float(data["main"]["temp"])
                feels_like = float(data["main"].get("feels_like", temp))
                humidity = float(data["main"].get("humidity", 65))
                pressure = float(data["main"].get("pressure", 1012))
                wind_speed = float(data["wind"].get("speed", 3.0)) * 3.6  # km/h
                rain = data.get("rain", {})
                precip_mm = float(rain.get("1h", rain.get("3h", 0.0)))
                owm_weather = data.get("weather", [{}])[0]
                description = owm_weather.get("description", "Clear sky")
                wmo_code = _owm_id_to_wmo(int(owm_weather.get("id", 802)))
                vis_km = round(float(data.get("visibility", 8000)) / 1000.0, 1)

                temp_min = float(data["main"].get("temp_min", temp - 2.5))
                temp_max = float(data["main"].get("temp_max", temp + 3.0))
                min_rainfall = 0.0
                max_rainfall = round(precip_mm * 2.2, 1) if precip_mm > 0 else 0.0

                result = {
                    "city": city,
                    "latitude": lat,
                    "longitude": lon,
                    "temperature": round(temp, 1),
                    "max_temperature": round(temp_max, 1),
                    "min_temperature": round(temp_min, 1),
                    "rainfall": round(precip_mm, 1),
                    "max_rainfall": max_rainfall,
                    "min_rainfall": min_rainfall,
                    "feels_like": round(feels_like, 1),
                    "apparent_temperature": round(feels_like, 1),
                    "humidity": humidity,
                    "pressure": pressure,
                    "wind_speed_kmh": round(wind_speed, 1),
                    "precipitation_mm": precip_mm,
                    "visibility_km": vis_km,
                    "weather_code": wmo_code,
                    "condition": description.title(),
                    "description": description.title(),
                    "source": "OpenWeatherMap Live API"
                }
                set_cached_telemetry(cache_key, result, ttl_seconds=900)
                return result
            else:
                logger.warning(f"OpenWeather API returned HTTP {r.status_code} for {city}; switching to Open-Meteo live telemetry.")
        except Exception as e:
            logger.warning(f"OpenWeather query failed for {city}: {e}")

    # Live meteorological fallback via Open-Meteo (real station/model readings, no API key needed)
    om_result = _fetch_open_meteo_current(city, lat, lon)
    if om_result:
        set_cached_telemetry(cache_key, om_result, ttl_seconds=900)
        return om_result

    # Offline safety fallback (only when network is unreachable)
    base_temp = 31.5 if city.lower() in ["delhi", "jaipur"] else 28.0
    base_precip = 18.5 if city.lower() in ["mumbai", "guwahati", "kolkata"] else 0.0
    return {
        "city": city,
        "latitude": lat,
        "longitude": lon,
        "temperature": base_temp,
        "max_temperature": round(base_temp + 3.5, 1),
        "min_temperature": round(base_temp - 3.0, 1),
        "rainfall": base_precip,
        "max_rainfall": round(base_precip * 2.5, 1),
        "min_rainfall": 0.0,
        "feels_like": round(base_temp + 3.0, 1),
        "apparent_temperature": round(base_temp + 3.0, 1),
        "humidity": 78.0 if city.lower() in ["mumbai", "kolkata", "chennai"] else 55.0,
        "pressure": 1008.0,
        "wind_speed_kmh": 22.0 if city.lower() in ["mumbai", "kolkata"] else 12.0,
        "precipitation_mm": base_precip,
        "visibility_km": 6.0 if base_precip > 0 else 8.5,
        "weather_code": 63 if base_precip > 0 else 2,
        "condition": "Heavy Rain & Monsoonal Flow" if base_precip > 0 else "Partly Cloudy",
        "description": "Heavy Rain & Monsoonal Flow" if base_precip > 0 else "Partly Cloudy",
        "source": "Offline Telemetry Baseline"
    }

