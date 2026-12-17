"""Fetches farm weather using Google Weather API (currentConditions) and
Open-Meteo (hourly + daily forecast). Both sources return data in a unified
Google API shape; `normalize` converts them to our internal format.

If GOOGLE_WEATHER_API_KEY is not set, only Open-Meteo is used (source="openmeteo").
Forecast results are cached per ~1 km grid cell (lat/lng floored to 2 dp).
"""
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.weather_models import WeatherCache

logger = logging.getLogger(__name__)

_OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
_GOOGLE_CURRENT_URL = "https://weather.googleapis.com/v1/currentConditions:lookup"

_IST_OFFSET = timedelta(hours=5, minutes=30)
_IST = timezone(_IST_OFFSET)
_IST_STR = "+05:30"

_CACHE_MINUTES_DEFAULT = 30
_MAX_STALE_HOURS = 6


class WeatherSourceError(Exception):
    pass


# ---------------------------------------------------------------------------
# Grid cell
# ---------------------------------------------------------------------------

def grid_cell(lat: float, lng: float) -> tuple[str, float, float]:
    """Floor lat/lng to 2 dp (~1 km cell). Returns (key, lat_g, lng_g)."""
    lat_g = math.floor(lat * 100) / 100
    lng_g = math.floor(lng * 100) / 100
    key = f"{lat_g:.2f},{lng_g:.2f}"
    return key, lat_g, lng_g


# ---------------------------------------------------------------------------
# Condition mapping
# ---------------------------------------------------------------------------

def condition_group(kind: Optional[str]) -> str:
    """Google condition type string → app WeatherKind."""
    if not kind:
        return "other"
    k = kind.upper()
    if k in {"CLEAR", "MOSTLY_CLEAR", "SUNNY"}:
        return "clear"
    if k in {"PARTLY_CLOUDY", "PARTLY_CLEAR"}:
        return "partlyCloudy"
    if k in {"MOSTLY_CLOUDY", "CLOUDY", "OVERCAST", "FOG", "FOGGY", "HAZE"}:
        return "cloudy"
    if "LIGHT_RAIN" in k or k in {"DRIZZLE", "LIGHT_DRIZZLE", "DRIZZLE_AND_FOG"}:
        return "lightRain"
    if "VERY_HEAVY" in k or "EXTREME" in k or "MODERATE_TO_HEAVY" in k:
        return "heavyRain"
    if "HEAVY" in k:
        return "heavyRain"
    if "RAIN" in k or "SHOWER" in k or k in {"SHOWERS"}:
        return "rain"
    if "THUNDER" in k or "LIGHTNING" in k or "STORM" in k or k in {"HAIL", "SQUALL"}:
        return "thunder"
    if "WIND" in k:
        return "windy"
    return "other"


# ---------------------------------------------------------------------------
# Normalize Google-shaped API data → internal format
# ---------------------------------------------------------------------------

def _fmt_ist(local_str: str) -> str:
    """'2026-12-16T08:00' → '2026-12-16T08:00:00+05:30'"""
    s = local_str if len(local_str) >= 16 else local_str + ":00"
    if len(s) == 16:
        s += ":00"
    return s + _IST_STR


def _parse_ist(ist_str: str) -> datetime:
    return datetime.fromisoformat(ist_str)


def _qpf_mm(qpf: dict) -> float:
    if not qpf:
        return 0.0
    qty = float(qpf.get("quantity") or 0)
    unit = (qpf.get("unit") or "MILLIMETERS").upper()
    return round(qty * 25.4, 2) if "INCH" in unit else qty


def _displaydate_to_str(dd: dict) -> str:
    return f"{dd['year']:04d}-{dd['month']:02d}-{dd['day']:02d}"


def normalize(current: dict, hourly: dict, daily: dict) -> dict:
    """Google-shaped inputs → internal data dict consumed by build_response."""
    forecast_hours = (hourly or {}).get("forecastHours") or []
    if not forecast_hours:
        raise WeatherSourceError("No hourly forecast data available")

    # --- Hours ---
    hours_out = []
    for h in forecast_hours:
        dd = h.get("displayDateTime", {})
        time_str = f"{dd.get('year', 2000):04d}-{dd.get('month', 1):02d}-{dd.get('day', 1):02d}T{dd.get('hours', 0):02d}:00"
        rain_pct = int((h.get("precipitation") or {}).get("probability", {}).get("percent") or 0)
        rain_mm = _qpf_mm((h.get("precipitation") or {}).get("qpf") or {})
        wind_spd = float(((h.get("wind") or {}).get("speed") or {}).get("value") or 0)
        wind_gst = float(((h.get("wind") or {}).get("gust") or {}).get("value") or 0)
        hours_out.append({
            "time": _fmt_ist(time_str),
            "tempC": round(float((h.get("temperature") or {}).get("degrees") or 0), 1),
            "humidity": int(h.get("relativeHumidity") or 0),
            "rainChance": rain_pct,
            "rainMm": rain_mm,
            "windKph": round(wind_spd, 1),
            "gustKph": round(wind_gst, 1),
            "thunderPct": int(h.get("thunderstormProbability") or 0),
            "condition": condition_group((h.get("weatherCondition") or {}).get("type")),
        })

    # --- Days ---
    days_out = []
    for d in (daily or {}).get("forecastDays") or []:
        dd = d.get("displayDate", {})
        date_str = _displaydate_to_str(dd)
        day_fc = d.get("daytimeForecast") or {}
        night_fc = d.get("nighttimeForecast") or {}
        rain_pct = int((day_fc.get("precipitation") or {}).get("probability", {}).get("percent") or 0)
        rain_mm = (
            _qpf_mm((day_fc.get("precipitation") or {}).get("qpf") or {})
            + _qpf_mm((night_fc.get("precipitation") or {}).get("qpf") or {})
        )
        days_out.append({
            "date": date_str,
            "maxC": round(float((d.get("maxTemperature") or {}).get("degrees") or 0), 1),
            "minC": round(float((d.get("minTemperature") or {}).get("degrees") or 0), 1),
            "rainChance": rain_pct,
            "rainMm": round(rain_mm, 1),
            "condition": condition_group((day_fc.get("weatherCondition") or {}).get("type")),
            "humidity": int(day_fc.get("relativeHumidity") or 0),
        })

    # --- Current ---
    rain_last_24h = 0.0
    cur_time_str = None
    cur_temp = 0.0
    cur_feels = 0.0
    cur_cond = "other"
    cur_hum = 0
    cur_wind = 0.0
    cur_gust = 0.0
    cur_rain_chance = 0
    has_google_current = False

    if current and current.get("currentTime"):
        has_google_current = True
        raw_time = current["currentTime"]
        try:
            ct_utc = datetime.fromisoformat(raw_time.replace("Z", "+00:00").split(".")[0] + "+00:00")
            ct_ist = ct_utc.astimezone(_IST)
            cur_time_str = _fmt_ist(ct_ist.strftime("%Y-%m-%dT%H:%M"))
        except (ValueError, AttributeError):
            cur_time_str = None
        cur_temp = round(float((current.get("temperature") or {}).get("degrees") or 0), 1)
        feels_src = current.get("feelsLikeTemperature") or current.get("temperature") or {}
        cur_feels = round(float(feels_src.get("degrees") or cur_temp), 1)
        cur_cond = condition_group((current.get("weatherCondition") or {}).get("type"))
        cur_hum = int(current.get("relativeHumidity") or 0)
        cur_wind = round(float(((current.get("wind") or {}).get("speed") or {}).get("value") or 0), 1)
        cur_gust = round(float(((current.get("wind") or {}).get("gust") or {}).get("value") or cur_wind), 1)
        cur_rain_chance = int((current.get("precipitation") or {}).get("probability", {}).get("percent") or 0)
        history_qpf = ((current.get("currentConditionsHistory") or {}).get("qpf") or {})
        rain_last_24h = float(history_qpf.get("quantity") or 0)
    elif hours_out:
        first = hours_out[0]
        cur_time_str = first["time"]
        cur_temp = first["tempC"]
        cur_feels = first["tempC"]
        cur_cond = first["condition"]
        cur_hum = first["humidity"]
        cur_wind = first["windKph"]
        cur_gust = first["gustKph"]
        cur_rain_chance = first["rainChance"]

    return {
        "_googleCurrent": has_google_current,
        "current": {
            "time": cur_time_str or (hours_out[0]["time"] if hours_out else ""),
            "tempC": cur_temp,
            "feelsLikeC": cur_feels,
            "condition": cur_cond,
            "humidity": cur_hum,
            "windKph": cur_wind,
            "gustKph": cur_gust,
            "rainChance": cur_rain_chance,
            "rainLast24hMm": rain_last_24h,
        },
        "hours": hours_out,
        "days": days_out,
    }


# ---------------------------------------------------------------------------
# Farm tips
# ---------------------------------------------------------------------------

_SPRAY_MAX_RAIN_PCT = 20
_SPRAY_MAX_GUST_KPH = 25
_SPRAY_MIN_HOUR = 6
_SPRAY_MAX_HOUR = 17
_SPRAY_WINDOW_HRS = 2

_DRY_MAX_RAIN_PCT = 30
_DRY_MAX_HUMIDITY = 70
_DRY_MIN_HOUR = 9
_DRY_MAX_HOUR = 16

_FERT_MAX_RAIN_MM_48H = 10.0

_RAIN_HEAVY_MM = 25.0
_RAIN_VERY_HEAVY_MM = 115.5
_GUST_WARNING_KPH = 40.0
_THUNDER_MIN_PCT = 40


def _compute_spraying(hours: list[dict], now_ist: datetime) -> dict:
    cutoff = now_ist + timedelta(hours=48)
    today_str = now_ist.strftime("%Y-%m-%d")
    now_floored = now_ist.replace(minute=0, second=0, microsecond=0)

    spray_hours = []
    for h in hours:
        t = _parse_ist(h["time"])
        if t < now_floored or t >= cutoff:
            continue
        if _SPRAY_MIN_HOUR <= t.hour < _SPRAY_MAX_HOUR:
            ok = (h["rainChance"] <= _SPRAY_MAX_RAIN_PCT and
                  h["gustKph"] <= _SPRAY_MAX_GUST_KPH)
            spray_hours.append((t, ok, h))

    today_spray = [(t, ok, h) for t, ok, h in spray_hours if t.strftime("%Y-%m-%d") == today_str]
    has_today_daylight = bool(today_spray)

    best_start = best_end = None
    run_start = run_end = None
    run_len = 0
    for t, ok, h in spray_hours:
        if ok:
            if run_start is None:
                run_start = t
            run_len += 1
            run_end = t
        else:
            if run_len >= _SPRAY_WINDOW_HRS:
                best_start = run_start
                best_end = run_end + timedelta(hours=1)
                break
            run_start = run_end = None
            run_len = 0
    if run_len >= _SPRAY_WINDOW_HRS and best_start is None:
        best_start = run_start
        best_end = run_end + timedelta(hours=1)

    if best_start is not None:
        day_label = "today" if best_start.strftime("%Y-%m-%d") == today_str else "tomorrow"
        if not has_today_daylight or day_label == "today":
            return {
                "status": "good", "day": day_label,
                "windowStart": _fmt_ist(best_start.strftime("%Y-%m-%dT%H:%M")),
                "windowEnd": _fmt_ist(best_end.strftime("%Y-%m-%dT%H:%M")),
            }
        else:
            reason = _spray_bad_reason(today_spray)
            return {
                "status": "bad", "day": "today", "reason": reason,
                "nextWindowStart": _fmt_ist(best_start.strftime("%Y-%m-%dT%H:%M")),
            }

    reason = _spray_bad_reason(today_spray) if today_spray else "rain"
    day = "today" if has_today_daylight else "tomorrow"
    return {"status": "bad", "day": day, "reason": reason, "nextWindowStart": None}


def _spray_bad_reason(spray_hours: list) -> str:
    for _, ok, h in spray_hours:
        if not ok and h["rainChance"] > _SPRAY_MAX_RAIN_PCT:
            return "rain"
    return "wind"


def _compute_drying(hours: list[dict], now_ist: datetime) -> dict:
    today_str = now_ist.strftime("%Y-%m-%d")
    tomorrow_str = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")

    for day_label, day_str in [("today", today_str), ("tomorrow", tomorrow_str)]:
        window = []
        for h in hours:
            t = _parse_ist(h["time"])
            if t.strftime("%Y-%m-%d") == day_str and _DRY_MIN_HOUR <= t.hour < _DRY_MAX_HOUR:
                window.append(h)
        if not window:
            continue
        max_rain = max(h["rainChance"] for h in window)
        max_hum = max(int(h.get("humidity") or 0) for h in window)
        if max_rain <= _DRY_MAX_RAIN_PCT and max_hum <= _DRY_MAX_HUMIDITY:
            return {"status": "good", "day": day_label, "humidity": max_hum, "maxRainChance": max_rain}
        reason = "rain" if max_rain > _DRY_MAX_RAIN_PCT else "humid"
        return {"status": "bad", "day": day_label, "reason": reason, "humidity": max_hum, "maxRainChance": max_rain}

    return {"status": "unknown"}


def _compute_fertilizer(hours: list[dict], days: list[dict], now_ist: datetime) -> dict:
    cutoff_48h = now_ist + timedelta(hours=48)
    rain_48h = sum(
        h["rainMm"]
        for h in hours
        if now_ist <= _parse_ist(h["time"]) < cutoff_48h
    )
    if rain_48h <= _FERT_MAX_RAIN_MM_48H:
        return {"status": "good"}

    ok_from: Optional[str] = None
    for d in days:
        if d["rainMm"] < 5.0:
            try:
                dday = datetime.strptime(d["date"], "%Y-%m-%d")
                if dday.date() > now_ist.date():
                    ok_from = d["date"]
                    break
            except ValueError:
                pass

    result: dict = {"status": "bad", "rainNext48hMm": round(rain_48h, 1)}
    if ok_from:
        result["okFrom"] = ok_from
    return result


def _compute_warnings(hours: list[dict], days: list[dict], now_ist: datetime) -> list[dict]:
    cutoff_24h = now_ist + timedelta(hours=24)
    today_str = now_ist.strftime("%Y-%m-%d")

    rain_24h = 0.0
    gust_max = 0.0
    gust_start: Optional[str] = None
    thunder_pct = 0
    thunder_start: Optional[str] = None

    for h in hours:
        t = _parse_ist(h["time"])
        if t < now_ist or t >= cutoff_24h:
            continue
        rain_24h += h.get("rainMm", 0)
        if h.get("gustKph", 0) > gust_max:
            gust_max = h["gustKph"]
            gust_start = h["time"]
        t_pct = h.get("thunderPct", 0)
        if t_pct > thunder_pct:
            thunder_pct = t_pct
            thunder_start = h["time"]

    warnings = []
    if rain_24h >= _RAIN_VERY_HEAVY_MM:
        warnings.append({"type": "heavyRain", "level": "veryHeavy", "rainMm": round(rain_24h),
                         "start": hours[0]["time"] if hours else None})
    elif rain_24h >= _RAIN_HEAVY_MM:
        warnings.append({"type": "heavyRain", "level": "heavy", "rainMm": round(rain_24h),
                         "start": hours[0]["time"] if hours else None})

    # Daily rain warnings for future days
    for d in days:
        if d["date"] == today_str:
            continue
        rain = d["rainMm"]
        if rain >= _RAIN_VERY_HEAVY_MM:
            warnings.append({"type": "heavyRain", "level": "veryHeavy",
                             "rainMm": round(rain), "date": d["date"]})
        elif rain >= _RAIN_HEAVY_MM:
            warnings.append({"type": "heavyRain", "level": "heavy",
                             "rainMm": round(rain), "date": d["date"]})

    if gust_max >= _GUST_WARNING_KPH and gust_start:
        warnings.append({"type": "strongWind", "gustKph": round(gust_max), "start": gust_start})
    if thunder_pct >= _THUNDER_MIN_PCT and thunder_start:
        warnings.append({"type": "thunder", "chance": thunder_pct, "start": thunder_start})

    return warnings


# ---------------------------------------------------------------------------
# Build response
# ---------------------------------------------------------------------------

def build_response(data: dict, cell: tuple, now: datetime, fetch_time: datetime,
                   stale: bool) -> dict:
    """Combine normalized weather data into the API response shape."""
    _key, lat_g, lng_g = cell
    now_ist = now.astimezone(_IST)
    now_floored = now_ist.replace(minute=0, second=0, microsecond=0)

    all_hours = data["hours"]
    all_days = data["days"]

    future_hours = [h for h in all_hours if _parse_ist(h["time"]) >= now_floored]
    today_str = now_ist.strftime("%Y-%m-%d")
    future_days = [d for d in all_days if d["date"] >= today_str][:5]

    for h in future_hours:
        t = _parse_ist(h["time"])
        h["sprayOk"] = (
            h["rainChance"] <= _SPRAY_MAX_RAIN_PCT
            and h["gustKph"] <= _SPRAY_MAX_GUST_KPH
            and _SPRAY_MIN_HOUR <= t.hour < _SPRAY_MAX_HOUR
        )

    spraying = _compute_spraying(future_hours, now_ist)
    drying = _compute_drying(future_hours, now_ist)
    fertilizer = _compute_fertilizer(future_hours, future_days, now_ist)
    warnings = _compute_warnings(future_hours, future_days, now_ist)

    cur = data["current"]
    source = "google" if data.get("_googleCurrent") else "openmeteo"
    fetched_at = fetch_time.astimezone(timezone.utc).isoformat()

    out_hours = [
        {
            "time": h["time"],
            "tempC": h["tempC"],
            "rainChance": h["rainChance"],
            "rainMm": h["rainMm"],
            "condition": h["condition"],
            "windKph": h["windKph"],
            "gustKph": h["gustKph"],
            "sprayOk": h["sprayOk"],
        }
        for h in future_hours
    ]
    out_days = [
        {
            "date": d["date"],
            "maxC": d["maxC"],
            "minC": d["minC"],
            "rainChance": d["rainChance"],
            "rainMm": d["rainMm"],
            "condition": d["condition"],
        }
        for d in future_days
    ]

    return {
        "source": source,
        "cell": {"lat": lat_g, "lng": lng_g},
        "stale": stale,
        "fetchedAt": fetched_at,
        "isSample": False,
        "current": {
            "time": cur["time"],
            "tempC": cur["tempC"],
            "feelsLikeC": cur["feelsLikeC"],
            "condition": cur["condition"],
            "humidity": cur["humidity"],
            "windKph": cur["windKph"],
            "gustKph": cur["gustKph"],
            "rainChance": cur["rainChance"],
        },
        "rainLast24hMm": cur["rainLast24hMm"],
        "hours": out_hours,
        "days": out_days,
        "tips": {
            "spraying": spraying,
            "drying": drying,
            "fertilizer": fertilizer,
        },
        "warnings": warnings,
        "officialWarnings": [],
    }


# ---------------------------------------------------------------------------
# Production fetcher
# ---------------------------------------------------------------------------

_WMO_TO_GOOGLE: dict[int, str] = {
    0: "CLEAR", 1: "MOSTLY_CLEAR", 2: "PARTLY_CLOUDY", 3: "CLOUDY",
    45: "FOG", 48: "FOG",
    51: "DRIZZLE", 53: "DRIZZLE", 55: "DRIZZLE", 56: "DRIZZLE", 57: "DRIZZLE",
    61: "LIGHT_RAIN", 63: "RAIN", 65: "HEAVY_RAIN",
    71: "SNOW", 73: "SNOW", 75: "HEAVY_SNOW",
    80: "RAIN_SHOWERS", 81: "RAIN_SHOWERS", 82: "HEAVY_RAIN_SHOWERS",
    95: "SCATTERED_THUNDERSTORMS", 96: "SCATTERED_THUNDERSTORMS", 99: "SCATTERED_THUNDERSTORMS",
}


def _om_to_g_hour(times: list, hourly: dict, i: int) -> dict:
    t_str = times[i]
    try:
        dt = datetime.strptime(t_str, "%Y-%m-%dT%H:%M")
    except ValueError:
        dt = datetime.now(_IST)
    temp = (hourly.get("temperature_2m") or [])[i] if i < len(hourly.get("temperature_2m") or []) else 0
    rain_pct = (hourly.get("precipitation_probability") or [])[i] or 0
    rain_mm = (hourly.get("precipitation") or [])[i] or 0
    code = int((hourly.get("weathercode") or [])[i] or 0)
    wind = (hourly.get("windspeed_10m") or [])[i] or 0
    gust = (hourly.get("windgusts_10m") or [])[i] or 0
    hum = (hourly.get("relativehumidity_2m") or [])[i] or 0
    return {
        "displayDateTime": {
            "year": dt.year, "month": dt.month, "day": dt.day,
            "hours": dt.hour, "utcOffset": "19800s",
        },
        "isDaytime": 6 <= dt.hour < 18,
        "weatherCondition": {"type": _WMO_TO_GOOGLE.get(code, "PARTLY_CLOUDY")},
        "temperature": {"degrees": temp, "unit": "CELSIUS"},
        "relativeHumidity": int(hum),
        "precipitation": {
            "probability": {"percent": int(rain_pct), "type": "RAIN"},
            "qpf": {"quantity": float(rain_mm), "unit": "MILLIMETERS"},
        },
        "thunderstormProbability": 50 if code in (95, 96, 99) else 0,
        "wind": {
            "speed": {"value": float(wind), "unit": "KILOMETERS_PER_HOUR"},
            "gust": {"value": float(gust), "unit": "KILOMETERS_PER_HOUR"},
        },
    }


def _om_to_g_day(times: list, daily: dict, i: int) -> dict:
    d_str = times[i]
    try:
        d = datetime.strptime(d_str, "%Y-%m-%d")
    except ValueError:
        d = datetime.now(_IST)
    hi = (daily.get("temperature_2m_max") or [])[i] or 0
    lo = (daily.get("temperature_2m_min") or [])[i] or 0
    rain_pct = int((daily.get("precipitation_probability_max") or [])[i] or 0)
    rain_mm = float((daily.get("precipitation_sum") or [])[i] or 0)
    code = int((daily.get("weathercode") or [])[i] or 0)
    cond_type = _WMO_TO_GOOGLE.get(code, "PARTLY_CLOUDY")
    half = {
        "weatherCondition": {"type": cond_type},
        "relativeHumidity": 70,
        "precipitation": {
            "probability": {"percent": rain_pct},
            "qpf": {"quantity": rain_mm / 2, "unit": "MILLIMETERS"},
        },
    }
    return {
        "displayDate": {"year": d.year, "month": d.month, "day": d.day},
        "maxTemperature": {"degrees": float(hi)},
        "minTemperature": {"degrees": float(lo)},
        "daytimeForecast": half,
        "nighttimeForecast": half,
    }


async def _fetch_open_meteo_as_google(lat: float, lng: float) -> tuple[dict, dict, dict]:
    """Fetch Open-Meteo data and shape it like Google API responses."""
    params = {
        "latitude": lat, "longitude": lng,
        "hourly": (
            "temperature_2m,relativehumidity_2m,apparent_temperature,"
            "precipitation_probability,precipitation,weathercode,"
            "windspeed_10m,windgusts_10m"
        ),
        "daily": (
            "temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,precipitation_sum,weathercode"
        ),
        "current_weather": "true",
        "timezone": "Asia/Calcutta",
        "forecast_days": 6,
        "past_days": 1,
        "windspeed_unit": "kmh",
    }
    async with httpx.AsyncClient(timeout=8) as client:
        resp = await client.get(_OPEN_METEO_URL, params=params)
        resp.raise_for_status()
        raw = resp.json()

    h_data = raw.get("hourly", {})
    h_times = h_data.get("time", [])
    g_hours = [_om_to_g_hour(h_times, h_data, i) for i in range(len(h_times))]

    d_data = raw.get("daily", {})
    d_times = d_data.get("time", [])
    g_days = [_om_to_g_day(d_times, d_data, i) for i in range(len(d_times))]

    return {}, {"forecastHours": g_hours}, {"forecastDays": g_days}


async def fetch_google(lat: float, lng: float) -> tuple[dict, dict, dict]:
    """Production fetcher: Open-Meteo for hourly/daily + Google for currentConditions (if key set)."""
    no_current, hourly, daily = await _fetch_open_meteo_as_google(lat, lng)

    api_key = getattr(settings, "GOOGLE_WEATHER_API_KEY", None)
    if not api_key:
        return no_current, hourly, daily

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                _GOOGLE_CURRENT_URL,
                params={"location.latitude": lat, "location.longitude": lng, "key": api_key},
            )
            if resp.status_code == 200:
                return resp.json(), hourly, daily
            logger.warning("Google currentConditions returned %s", resp.status_code)
    except Exception as exc:
        logger.warning("Google currentConditions fetch failed: %s", exc)

    return no_current, hourly, daily


# ---------------------------------------------------------------------------
# Cache + public API
# ---------------------------------------------------------------------------

def _cache_minutes() -> int:
    return getattr(settings, "WEATHER_CACHE_MINUTES", _CACHE_MINUTES_DEFAULT)


async def farm_weather(session: AsyncSession, lat: float, lng: float,
                       now: datetime, fetcher) -> dict:
    """Return a WeatherReport for the given lat/lng, using the grid cell cache."""
    cell = grid_cell(lat, lng)
    _key, lat_g, lng_g = cell

    result = await session.execute(
        select(WeatherCache).where(
            WeatherCache.lat_grid == lat_g,
            WeatherCache.lng_grid == lng_g,
        )
    )
    cached = result.scalar_one_or_none()

    cache_ttl = timedelta(minutes=_cache_minutes())
    now_utc = now.astimezone(timezone.utc)

    if cached:
        fetched_at = cached.fetched_at
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age = now_utc - fetched_at.astimezone(timezone.utc)

        if age < cache_ttl:
            data = json.loads(cached.data_json)
            return build_response(data, cell, now, fetched_at, stale=False)

        try:
            raw = await fetcher(lat_g, lng_g)
            data = normalize(*raw)
        except Exception as exc:
            if age < timedelta(hours=_MAX_STALE_HOURS):
                data = json.loads(cached.data_json)
                return build_response(data, cell, now, fetched_at, stale=True)
            raise WeatherSourceError(
                f"Weather data is too stale ({age}) and refresh failed: {exc}"
            ) from exc

        cached.data_json = json.dumps(data)
        cached.fetched_at = now_utc
        await session.commit()
        return build_response(data, cell, now, now_utc, stale=False)

    try:
        raw = await fetcher(lat_g, lng_g)
        data = normalize(*raw)
    except Exception as exc:
        raise WeatherSourceError(f"Weather fetch failed: {exc}") from exc

    session.add(WeatherCache(
        lat_grid=lat_g, lng_grid=lng_g,
        fetched_at=now_utc, data_json=json.dumps(data),
    ))
    await session.commit()
    return build_response(data, cell, now, now_utc, stale=False)


async def get_weather(lat: float, lng: float, session: AsyncSession) -> dict:
    """Backwards-compatible wrapper used by the router."""
    now = datetime.now(timezone.utc)
    return await farm_weather(session, lat, lng, now=now, fetcher=fetch_google)
