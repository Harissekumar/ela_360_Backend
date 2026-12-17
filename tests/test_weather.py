"""Weather feature: reading Google's answer, the farm-tip rules, the ~2 km
grid cache, and the API. Google is never called: a fake fetcher returns
answers shaped like the Google Weather API examples
(https://developers.google.com/maps/documentation/weather).
"""
from datetime import date, datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.config import settings
from app.db.session import Base, async_session_factory, engine
from app.db.weather_models import WeatherCache
from app.main import app
from app.services import weather_service as ws

IST = timezone(timedelta(hours=5, minutes=30))
# Saturday 12 Dec 2026, 8:20 am in Kumily.
NOW = datetime(2026, 12, 12, 8, 20, tzinfo=IST)
KUMILY = (9.6050, 77.1650)


def g_hour(t: datetime, temp=22, rain=0, mm=0.0, wind=6, gust=12, thunder=0,
           hum=70, kind="PARTLY_CLOUDY"):
    utc = t.astimezone(timezone.utc)
    return {
        "interval": {"startTime": utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "endTime": (utc + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        "displayDateTime": {"year": t.year, "month": t.month, "day": t.day,
                            "hours": t.hour, "utcOffset": "19800s"},
        "isDaytime": 6 <= t.hour < 18,
        "weatherCondition": {"type": kind, "description": {"text": "x", "languageCode": "en"}},
        "temperature": {"degrees": temp, "unit": "CELSIUS"},
        "relativeHumidity": hum,
        "precipitation": {"probability": {"percent": rain, "type": "RAIN"},
                          "qpf": {"quantity": mm, "unit": "MILLIMETERS"}},
        "thunderstormProbability": thunder,
        "wind": {"speed": {"value": wind, "unit": "KILOMETERS_PER_HOUR"},
                 "gust": {"value": gust, "unit": "KILOMETERS_PER_HOUR"}},
    }


def g_day(d: date, hi=27, lo=18, rain=10, mm=0.0, kind="PARTLY_CLOUDY"):
    half = {"weatherCondition": {"type": kind}, "relativeHumidity": 70,
            "precipitation": {"probability": {"percent": rain}, "qpf": {"quantity": mm / 2, "unit": "MILLIMETERS"}}}
    return {"displayDate": {"year": d.year, "month": d.month, "day": d.day},
            "maxTemperature": {"degrees": hi}, "minTemperature": {"degrees": lo},
            "daytimeForecast": half, "nighttimeForecast": half}


def g_current(t: datetime, temp=22, rain_24h=46.0, kind="RAIN_SHOWERS"):
    return {"currentTime": t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z"),
            "timeZone": {"id": "Asia/Kolkata"}, "isDaytime": True,
            "weatherCondition": {"type": kind}, "temperature": {"degrees": temp},
            "feelsLikeTemperature": {"degrees": temp + 1}, "relativeHumidity": 94,
            "precipitation": {"probability": {"percent": 80}},
            "wind": {"speed": {"value": 12}, "gust": {"value": 38}},
            "currentConditionsHistory": {"qpf": {"quantity": rain_24h, "unit": "MILLIMETERS"}}}


def hours_from(start: datetime, n: int, fn):
    base = start.replace(minute=0, second=0, microsecond=0)
    return [fn(base + timedelta(hours=i)) for i in range(n)]


def monsoon():
    """Rain all of Saturday (~70 mm by night), dry Sunday morning."""
    def h(t):
        if t.date() == NOW.date():
            return g_hour(t, rain=85, mm=6.0 if t.hour < 20 else 0.5, hum=94, kind="RAIN_SHOWERS")
        if t.hour < 13:
            return g_hour(t, rain=10, mm=0, hum=80, kind="CLOUDY")
        return g_hour(t, rain=60, mm=1.0, hum=90, kind="LIGHT_RAIN")
    hourly = {"forecastHours": hours_from(NOW, 48, h), "timeZone": {"id": "Asia/Kolkata"}}
    d0 = NOW.date()
    daily = {"forecastDays": [g_day(d0, rain=90, mm=70, kind="HEAVY_RAIN"), g_day(d0 + timedelta(1), mm=8),
                              g_day(d0 + timedelta(2), mm=22, kind="RAIN_SHOWERS"),
                              g_day(d0 + timedelta(3), mm=3), g_day(d0 + timedelta(4), mm=130, kind="HEAVY_RAIN")]}
    return g_current(NOW), hourly, daily


def dry_day(windy_from=14):
    def h(t):
        return g_hour(t, temp=29, rain=5, hum=58, kind="CLEAR",
                      wind=22 if t.hour >= windy_from else 8, gust=30 if t.hour >= windy_from else 15)
    hourly = {"forecastHours": hours_from(NOW, 48, h)}
    d0 = NOW.date()
    daily = {"forecastDays": [g_day(d0 + timedelta(i), hi=31, lo=17, rain=5, kind="CLEAR") for i in range(5)]}
    return g_current(NOW, temp=27, rain_24h=0, kind="CLEAR"), hourly, daily


def response(raw, now=NOW):
    data = ws.normalize(*raw)
    return ws.build_response(data, ws.grid_cell(*KUMILY), now, now, stale=False)


# ── Reading Google's answer ─────────────────────────────────────────────

def test_grid_cell_snaps_to_about_2_km():
    key, lat, lng = ws.grid_cell(*KUMILY)
    assert key == "9.60,77.16" and (lat, lng) == (9.60, 77.16)
    # 500 m away, same cell; 3 km away, another cell.
    assert ws.grid_cell(9.6080, 77.1640)[0] == key
    assert ws.grid_cell(9.6320, 77.1650)[0] != key


def test_condition_groups():
    g = ws.condition_group
    assert g("CLEAR") == "clear" and g("MOSTLY_CLOUDY") == "cloudy"
    assert g("LIGHT_RAIN_SHOWERS") == "lightRain" and g("RAIN_SHOWERS") == "rain"
    assert g("HEAVY_RAIN") == "heavyRain" and g("MODERATE_TO_HEAVY_RAIN") == "heavyRain"
    assert g("SCATTERED_THUNDERSTORMS") == "thunder" and g("HAIL") == "thunder"
    assert g(None) == "other" and g("SNOW") == "other"


def test_normalize_keeps_local_time_and_metric_values():
    data = ws.normalize(*monsoon())
    first = data["hours"][0]
    assert first["time"] == "2026-12-12T08:00:00+05:30"
    assert first["rainChance"] == 85 and first["rainMm"] == 6.0 and first["condition"] == "rain"
    assert data["current"]["rainLast24hMm"] == 46.0
    assert data["current"]["time"].startswith("2026-12-12T08:20:00")
    assert data["days"][0] == {"date": "2026-12-12", "maxC": 27.0, "minC": 18.0, "rainChance": 90,
                               "rainMm": 70.0, "condition": "heavyRain", "humidity": 70}


def test_inches_are_turned_into_mm():
    h = g_hour(NOW)
    h["precipitation"]["qpf"] = {"quantity": 1, "unit": "INCHES"}
    assert ws.normalize({}, {"forecastHours": [h]}, {})["hours"][0]["rainMm"] == 25.4


def test_no_hourly_forecast_is_an_error_not_an_empty_screen():
    with pytest.raises(ws.WeatherSourceError):
        ws.normalize({}, {"forecastHours": []}, {})


# ── Farm tips ───────────────────────────────────────────────────────────

def test_monsoon_day_says_not_today_and_warns():
    r = response(monsoon())
    spray = r["tips"]["spraying"]
    assert spray["status"] == "bad" and spray["reason"] == "rain" and spray["day"] == "today"
    # Sunday is dry until 1 pm, then rain: needs 4 dry hours ahead → 6 am–10 am starts.
    assert spray["nextWindowStart"] == "2026-12-13T06:00:00+05:30"
    assert r["tips"]["drying"]["status"] == "bad" and r["tips"]["drying"]["reason"] == "rain"
    fert = r["tips"]["fertilizer"]
    assert fert["status"] == "bad" and fert["rainNext48hMm"] > 20
    assert fert["okFrom"] == "2026-12-15"  # Tue: first day from day 2 with ≤ 5 mm
    kinds = [w["type"] for w in r["warnings"]]
    assert kinds.count("heavyRain") == 2  # tonight (hourly) and Wed (daily, 130 mm)
    tonight = r["warnings"][0]
    assert tonight["level"] == "heavy" and tonight["rainMm"] >= 65
    wed = [w for w in r["warnings"] if w.get("date") == "2026-12-16"][0]
    assert wed["level"] == "veryHeavy"
    assert r["rainLast24hMm"] == 46.0
    assert r["officialWarnings"] == []


def test_dry_day_gives_a_morning_spraying_window_before_the_wind():
    r = response(dry_day(windy_from=14))
    spray = r["tips"]["spraying"]
    assert spray == {"status": "good", "day": "today",
                     "windowStart": "2026-12-12T08:00:00+05:30",
                     "windowEnd": "2026-12-12T14:00:00+05:30"}
    assert r["tips"]["drying"] == {"status": "good", "day": "today", "humidity": 58, "maxRainChance": 5}
    assert r["tips"]["fertilizer"]["status"] == "good"
    assert r["warnings"] == []
    assert [h["sprayOk"] for h in r["hours"][:7]] == [True] * 6 + [False]


def test_windy_all_day_says_wind_not_rain():
    r = response(dry_day(windy_from=0))
    assert r["tips"]["spraying"]["status"] == "bad"
    assert r["tips"]["spraying"]["reason"] == "wind"


def test_evening_talks_about_tomorrow():
    evening = NOW.replace(hour=19)
    r = response(dry_day(windy_from=14), now=evening)
    assert r["tips"]["spraying"]["day"] == "tomorrow"
    assert r["tips"]["drying"]["day"] == "tomorrow"
    assert r["hours"][0]["time"] == "2026-12-12T19:00:00+05:30"


def test_strong_wind_and_thunder_warnings():
    def h(t):
        return g_hour(t, gust=45 if t.hour == 15 else 10, thunder=60 if t.hour == 16 else 0)
    hourly = {"forecastHours": hours_from(NOW, 48, h)}
    r = response((g_current(NOW), hourly, {"forecastDays": []}))
    w = {x["type"]: x for x in r["warnings"]}
    assert w["strongWind"]["gustKph"] == 45 and w["strongWind"]["start"].startswith("2026-12-12T15")
    assert w["thunder"]["chance"] == 60 and w["thunder"]["start"].startswith("2026-12-12T16")


# ── Cache and API ───────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def clean_weather():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_session_factory() as s:
        await s.execute(delete(WeatherCache))
        await s.commit()
    yield
    async with async_session_factory() as s:
        await s.execute(delete(WeatherCache))
        await s.commit()


class FakeGoogle:
    def __init__(self, raw=None, fail=False):
        self.calls, self.raw, self.fail = [], raw or dry_day(), fail

    async def __call__(self, lat, lng):
        self.calls.append((lat, lng))
        if self.fail:
            raise RuntimeError("network down")
        return self.raw


async def _get(lat, lng, now, fetcher):
    async with async_session_factory() as s:
        r = await ws.farm_weather(s, lat, lng, now=now, fetcher=fetcher)
        await s.commit()
        return r


async def test_one_call_per_cell_per_hour(clean_weather):
    g = FakeGoogle()
    a = await _get(*KUMILY, NOW, g)
    b = await _get(9.6080, 77.1640, NOW + timedelta(minutes=30), g)  # neighbour, same cell
    assert len(g.calls) == 1 and g.calls[0] == (9.60, 77.16)  # Google sees the cell, not the farm
    assert a["cell"] == b["cell"] == {"lat": 9.60, "lng": 77.16}
    await _get(*KUMILY, NOW + timedelta(minutes=61), g)
    assert len(g.calls) == 2


async def test_old_forecast_is_shown_as_stale_when_google_fails(clean_weather):
    await _get(*KUMILY, NOW, FakeGoogle())
    r = await _get(*KUMILY, NOW + timedelta(hours=2), FakeGoogle(fail=True))
    assert r["stale"] is True
    assert r["fetchedAt"].startswith("2026-12-12T02:50")  # 8:20 IST in UTC
    with pytest.raises(ws.WeatherSourceError):
        await _get(*KUMILY, NOW + timedelta(hours=13), FakeGoogle(fail=True))


async def test_api_returns_weather(clean_weather, monkeypatch):
    monkeypatch.setattr(ws, "fetch_google", FakeGoogle(monsoon()))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/weather/farm", params={"lat": KUMILY[0], "lng": KUMILY[1]})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "google" and body["current"]["condition"] == "rain"
    assert set(body["tips"]) == {"spraying", "drying", "fertilizer"}


async def test_api_without_a_key_uses_openmeteo(clean_weather, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_WEATHER_API_KEY", None)
    monkeypatch.setattr(ws, "fetch_google", FakeGoogle(dry_day()))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/weather/farm", params={"lat": KUMILY[0], "lng": KUMILY[1]})
    assert r.status_code == 200
    body = r.json()
    assert set(body["tips"]) == {"spraying", "drying", "fertilizer"}


async def test_api_rejects_missing_params(clean_weather):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/weather/farm")  # no lat/lng
    assert r.status_code == 422
