"""Fetches farm weather using two sources:
  - Google Weather API (currentConditions:lookup) — current snapshot, used when
    GOOGLE_WEATHER_API_KEY is set.  Google's forecast endpoints are not yet live
    (forecastHours / forecastDays return 404 for all API keys), so we cannot use
    Google alone.
  - Open-Meteo — free hourly + daily forecast used for the farm tips (spraying,
    drying, fertilizer), chart, and 5-day view.  No key required.
The combined response matches the WeatherReport shape Flutter expects.
"""
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.weather_models import WeatherCache

logger = logging.getLogger(__name__)

_OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
_GOOGLE_CURRENT_URL = "https://weather.googleapis.com/v1/currentConditions:lookup"

# IST = UTC+5:30, no DST — fixed offset avoids tzdata package dependency.
_IST_OFFSET = timedelta(hours=5, minutes=30)
_IST = timezone(_IST_OFFSET)
_IST_STR = "+05:30"

_CACHE_MINUTES_DEFAULT = 30


def _cache_minutes() -> int:
    return getattr(settings, "WEATHER_CACHE_MINUTES", _CACHE_MINUTES_DEFAULT)


# ---------------------------------------------------------------------------
# WMO weather code → app WeatherKind string
# ---------------------------------------------------------------------------

def _wmo_condition(code: Optional[int]) -> str:
    if code is None:
        return "other"
    if code == 0 or code == 1:
        return "clear"
    if code == 2:
        return "partlyCloudy"
    if code == 3 or code in (45, 48):
        return "cloudy"
    if code in (51, 53, 55, 56, 57, 61):
        return "lightRain"
    if code in (63, 80, 81):
        return "rain"
    if code in (65, 67, 82):
        return "heavyRain"
    if code in (95, 96, 99):
        return "thunder"
    if code in (71, 73, 75, 77, 85, 86):
        return "other"
    return "other"


# ---------------------------------------------------------------------------
# Fetch from Google Weather API (currentConditions only — forecast not live yet)
# ---------------------------------------------------------------------------

async def _fetch_google_current(lat: float, lng: float) -> Optional[dict]:
    """Return Google currentConditions dict, or None if no key / request fails."""
    api_key = getattr(settings, "GOOGLE_WEATHER_API_KEY", None)
    if not api_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                _GOOGLE_CURRENT_URL,
                params={"location.latitude": lat, "location.longitude": lng, "key": api_key},
            )
            if resp.status_code == 200:
                return resp.json()
            logger.warning("Google currentConditions returned %s", resp.status_code)
    except Exception as exc:
        logger.warning("Google currentConditions fetch failed: %s", exc)
    return None


# ---------------------------------------------------------------------------
# Fetch from Open-Meteo
# ---------------------------------------------------------------------------

async def _fetch_open_meteo(lat: float, lng: float) -> dict:
    params = {
        "latitude": lat,
        "longitude": lng,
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
        "forecast_days": 5,
        "past_days": 1,  # for rain last 24 h
        "windspeed_unit": "kmh",
    }
    async with httpx.AsyncClient(timeout=8) as client:
        resp = await client.get(_OPEN_METEO_URL, params=params)
        resp.raise_for_status()
        return resp.json()


# ---------------------------------------------------------------------------
# Transform Open-Meteo → WeatherReport (the shape Flutter expects)
# ---------------------------------------------------------------------------

def _fmt_ist(local_str: str) -> str:
    """'2026-12-16T08:00' → '2026-12-16T08:00:00+05:30'"""
    s = local_str if len(local_str) >= 16 else local_str + ":00"
    if len(s) == 16:
        s += ":00"
    return s + _IST_STR


def _parse_ist(local_str: str) -> datetime:
    """Parse an Open-Meteo local time string as IST datetime."""
    return datetime.fromisoformat(_fmt_ist(local_str))


def _zip_hourly(raw: dict) -> list[dict]:
    h = raw.get("hourly", {})
    times = h.get("time", [])
    return [
        {
            "time": times[i],
            "tempC": h.get("temperature_2m", [None] * len(times))[i],
            "feelsLikeC": h.get("apparent_temperature", [None] * len(times))[i],
            "humidity": h.get("relativehumidity_2m", [None] * len(times))[i],
            "rainChance": h.get("precipitation_probability", [0] * len(times))[i] or 0,
            "rainMm": h.get("precipitation", [0] * len(times))[i] or 0.0,
            "windKph": h.get("windspeed_10m", [0] * len(times))[i] or 0.0,
            "gustKph": h.get("windgusts_10m", [0] * len(times))[i] or 0.0,
            "code": h.get("weathercode", [0] * len(times))[i],
        }
        for i in range(len(times))
    ]


def _zip_daily(raw: dict) -> list[dict]:
    d = raw.get("daily", {})
    times = d.get("time", [])
    return [
        {
            "date": times[i],
            "maxC": d.get("temperature_2m_max", [None] * len(times))[i],
            "minC": d.get("temperature_2m_min", [None] * len(times))[i],
            "rainChance": d.get("precipitation_probability_max", [0] * len(times))[i] or 0,
            "rainMm": d.get("precipitation_sum", [0] * len(times))[i] or 0.0,
            "code": d.get("weathercode", [0] * len(times))[i],
        }
        for i in range(len(times))
    ]


def build_report(raw: dict, now: datetime, google_current: Optional[dict] = None) -> dict:
    now_ist = now.astimezone(_IST)
    all_hours = _zip_hourly(raw)
    all_days = _zip_daily(raw)

    # Hours from now onwards (up to 24 future hours).
    future_hours = []
    for h in all_hours:
        t = _parse_ist(h["time"])
        if t >= now_ist:
            future_hours.append(h)
        if len(future_hours) >= 24:
            break

    # Mark spray-ok on each hour.
    for h in future_hours:
        t = _parse_ist(h["time"])
        h["sprayOk"] = (
            h["rainChance"] <= _SPRAY_MAX_RAIN_PCT
            and h["gustKph"] <= _SPRAY_MAX_GUST_KPH
            and _SPRAY_MIN_HOUR <= t.hour < _SPRAY_MAX_HOUR
        )

    # Daily: skip today if it's the past-day entry, keep 5 days from today.
    today_str = now_ist.strftime("%Y-%m-%d")
    future_days = [d for d in all_days if d["date"] >= today_str][:5]

    # Rain last 24 h: sum past hours.
    cutoff_ago = now_ist - timedelta(hours=24)
    rain_last_24h = sum(
        h["rainMm"]
        for h in all_hours
        if cutoff_ago <= _parse_ist(h["time"]) <= now_ist
    )

    # Current conditions: prefer Google currentConditions (live, more precise),
    # fall back to blending Open-Meteo current_weather + nearest hourly slot.
    nearest = future_hours[0] if future_hours else {}
    if google_current:
        # Google currentConditions response shape
        gc = google_current
        def _g(node, *keys, default=0):
            for k in keys:
                node = (node or {}).get(k) if isinstance(node, dict) else None
            return node if node is not None else default

        current_time_raw = gc.get("currentTime", now_ist.strftime("%Y-%m-%dT%H:%M:%SZ"))
        # currentTime is in UTC ISO format; convert to IST string
        try:
            ct_utc = datetime.fromisoformat(current_time_raw.replace("Z", "+00:00"))
            ct_ist = ct_utc.astimezone(_IST)
            current_time_str = _fmt_ist(ct_ist.strftime("%Y-%m-%dT%H:%M"))
        except (ValueError, AttributeError):
            current_time_str = _fmt_ist(now_ist.strftime("%Y-%m-%dT%H:%M"))

        gc_condition_raw = _g(gc, "weatherCondition", "type", default=None)
        # Google condition types → app WeatherKind
        _GC_MAP = {
            "CLEAR": "clear", "MOSTLY_CLEAR": "clear", "SUNNY": "clear",
            "PARTLY_CLOUDY": "partlyCloudy", "MOSTLY_CLOUDY": "cloudy",
            "CLOUDY": "cloudy", "OVERCAST": "cloudy", "FOG": "cloudy",
            "LIGHT_RAIN": "lightRain", "DRIZZLE": "lightRain",
            "RAIN": "rain", "SHOWERS": "rain",
            "HEAVY_RAIN": "heavyRain", "HEAVY_SHOWERS": "heavyRain",
            "THUNDERSTORM": "thunder", "THUNDER": "thunder",
            "WINDY": "windy",
        }
        gc_condition = _GC_MAP.get((gc_condition_raw or "").upper(), "other")

        current = {
            "time": current_time_str,
            "tempC": round(float(_g(gc, "temperature", "degrees")), 1),
            "feelsLikeC": round(float(_g(gc, "feelsLikeTemperature", "degrees") or _g(gc, "temperature", "degrees")), 1),
            "condition": gc_condition,
            "humidity": int(_g(gc, "relativeHumidity", default=nearest.get("humidity", 0))),
            "windKph": round(float(_g(gc, "wind", "speed", "value")), 1),
            "gustKph": round(float(_g(gc, "wind", "gust", "value") or _g(gc, "wind", "speed", "value")), 1),
            "rainChance": int(_g(gc, "precipitation", "probability", "percent", default=nearest.get("rainChance", 0))),
        }
        logger.info("weather: current snapshot from Google Weather API")
    else:
        cw = raw.get("current_weather", {})
        current = {
            "time": _fmt_ist(cw.get("time", now_ist.strftime("%Y-%m-%dT%H:%M"))),
            "tempC": round(float(cw.get("temperature", nearest.get("tempC", 0))), 1),
            "feelsLikeC": round(float(nearest.get("feelsLikeC") or cw.get("temperature", 0)), 1),
            "condition": _wmo_condition(cw.get("weathercode", nearest.get("code"))),
            "humidity": int(nearest.get("humidity") or 0),
            "windKph": round(float(cw.get("windspeed", nearest.get("windKph", 0))), 1),
            "gustKph": round(float(nearest.get("gustKph") or cw.get("windspeed", 0)), 1),
            "rainChance": int(nearest.get("rainChance", 0)),
        }

    # Build output hours / days (convert codes to condition strings).
    out_hours = [
        {
            "time": _fmt_ist(h["time"]),
            "tempC": round(float(h["tempC"] or 0), 1),
            "rainChance": int(h["rainChance"]),
            "rainMm": round(float(h["rainMm"]), 2),
            "condition": _wmo_condition(h["code"]),
            "windKph": round(float(h["windKph"]), 1),
            "gustKph": round(float(h["gustKph"]), 1),
            "sprayOk": h["sprayOk"],
        }
        for h in future_hours
    ]
    out_days = [
        {
            "date": d["date"],
            "maxC": round(float(d["maxC"] or 0), 1),
            "minC": round(float(d["minC"] or 0), 1),
            "rainChance": int(d["rainChance"]),
            "rainMm": round(float(d["rainMm"]), 1),
            "condition": _wmo_condition(d["code"]),
        }
        for d in future_days
    ]

    spraying = _compute_spraying(future_hours, now_ist)
    drying = _compute_drying(future_hours, now_ist)
    fertilizer = _compute_fertilizer(future_hours, out_days, now_ist)
    warnings = _compute_warnings(future_hours, now_ist)

    return {
        "isSample": False,
        "fetchedAtLocal": _fmt_ist(now_ist.strftime("%Y-%m-%dT%H:%M")),
        "current": current,
        "rainLast24hMm": round(rain_last_24h, 1),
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


def _compute_spraying(hours: list[dict], now_ist: datetime) -> dict:
    cutoff = now_ist + timedelta(hours=48)
    today_str = now_ist.strftime("%Y-%m-%d")
    tomorrow_str = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")

    run = 0
    good_start: Optional[datetime] = None
    for h in hours:
        t = _parse_ist(h["time"])
        if t < now_ist or t >= cutoff:
            continue
        ok = (
            h["rainChance"] <= _SPRAY_MAX_RAIN_PCT
            and h["gustKph"] <= _SPRAY_MAX_GUST_KPH
            and _SPRAY_MIN_HOUR <= t.hour < _SPRAY_MAX_HOUR
        )
        if ok:
            run += 1
            if run == 1:
                good_start = t
            if run >= _SPRAY_WINDOW_HRS:
                window_end = t + timedelta(hours=1)
                day = "today" if good_start.strftime("%Y-%m-%d") == today_str else "tomorrow"
                return {
                    "status": "good",
                    "day": day,
                    "windowStart": _fmt_ist(good_start.strftime("%Y-%m-%dT%H:%M")),
                    "windowEnd": _fmt_ist(window_end.strftime("%Y-%m-%dT%H:%M")),
                }
        else:
            run = 0
            good_start = None

    for h in hours:
        t = _parse_ist(h["time"])
        if t < now_ist or t >= cutoff:
            continue
        if _SPRAY_MIN_HOUR <= t.hour < _SPRAY_MAX_HOUR:
            reason = "rain" if h["rainChance"] > _SPRAY_MAX_RAIN_PCT else "wind"
            return {"status": "bad", "day": "today", "reason": reason, "nextWindowStart": None}

    return {"status": "bad", "day": "later", "reason": "rain", "nextWindowStart": None}


def _compute_drying(hours: list[dict], now_ist: datetime) -> dict:
    today_str = now_ist.strftime("%Y-%m-%d")
    tomorrow_str = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")

    for day_label, day_str in [("today", today_str), ("tomorrow", tomorrow_str)]:
        window = [
            h for h in hours
            if h["time"][:10] == day_str
            and _DRY_MIN_HOUR <= _parse_ist(h["time"]).hour < _DRY_MAX_HOUR
        ]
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


def _compute_warnings(hours: list[dict], now_ist: datetime) -> list[dict]:
    cutoff_24h = now_ist + timedelta(hours=24)
    rain_24h = 0.0
    thunder_pct = 0
    thunder_start: Optional[str] = None
    gust_max = 0.0
    gust_start: Optional[str] = None

    for h in hours:
        t = _parse_ist(h["time"])
        if t < now_ist or t >= cutoff_24h:
            continue
        rain_24h += h.get("rainMm", 0)
        if h.get("condition") == "thunder" or _wmo_condition(h.get("code")) == "thunder":
            if h["rainChance"] > thunder_pct:
                thunder_pct = h["rainChance"]
                if thunder_start is None:
                    thunder_start = _fmt_ist(h["time"])
        if h.get("gustKph", 0) > gust_max:
            gust_max = h["gustKph"]
            gust_start = _fmt_ist(h["time"])

    warnings = []
    if rain_24h >= 64:
        warnings.append({"type": "heavyRain", "level": "veryHeavy", "rainMm": round(rain_24h), "start": _fmt_ist(hours[0]["time"]) if hours else None})
    elif rain_24h >= 25:
        warnings.append({"type": "heavyRain", "level": "heavy", "rainMm": round(rain_24h), "start": _fmt_ist(hours[0]["time"]) if hours else None})

    if gust_max >= 60 and gust_start:
        warnings.append({"type": "strongWind", "gustKph": round(gust_max), "start": gust_start})

    if thunder_pct >= 40 and thunder_start:
        warnings.append({"type": "thunder", "chance": thunder_pct, "start": thunder_start})

    return warnings


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def get_weather(lat: float, lng: float, session: AsyncSession) -> dict:
    """
    Return a WeatherReport for the given lat/lng.
    Current snapshot: Google Weather API (if GOOGLE_WEATHER_API_KEY is set).
    Hourly + daily forecast: Open-Meteo (always, free, no key needed).
    Caches the combined result per ~2 km grid cell.
    """
    import asyncio

    lat_g = round(lat, 2)
    lng_g = round(lng, 2)

    result = await session.execute(
        select(WeatherCache).where(
            WeatherCache.lat_grid == lat_g,
            WeatherCache.lng_grid == lng_g,
        )
    )
    cached = result.scalar_one_or_none()

    now = datetime.now(timezone.utc)
    cache_ttl = timedelta(minutes=_cache_minutes())

    if cached:
        fetched_at = cached.fetched_at
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if (now - fetched_at) < cache_ttl:
            try:
                data = json.loads(cached.data_json)
                data["stale"] = False
                return data
            except (json.JSONDecodeError, KeyError):
                pass

    # Fetch both sources in parallel; Google is optional.
    try:
        raw, google_current = await asyncio.gather(
            _fetch_open_meteo(lat_g, lng_g),
            _fetch_google_current(lat_g, lng_g),
        )
    except Exception as exc:
        logger.error("weather_service: Open-Meteo fetch failed: %s", exc)
        if cached:
            try:
                data = json.loads(cached.data_json)
                data["stale"] = True
                return data
            except (json.JSONDecodeError, KeyError):
                pass
        raise

    report = build_report(raw, now, google_current=google_current)
    report_json = json.dumps(report)

    if cached:
        cached.data_json = report_json
        cached.fetched_at = now
    else:
        session.add(WeatherCache(lat_grid=lat_g, lng_grid=lng_g, fetched_at=now, data_json=report_json))
    await session.commit()

    return report
