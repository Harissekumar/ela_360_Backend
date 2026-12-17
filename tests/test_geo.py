"""PIN code → approximate farm location. Google is never called: the fake
answers follow the Geocoding API's documented shape
(https://developers.google.com/maps/documentation/geocoding/requests-geocoding).
"""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.config import settings
from app.db.geo_models import PincodeLocation
from app.db.session import Base, async_session_factory, engine
from app.main import app
from app.services import geo_service as gs

KUMILY = {
    "status": "OK",
    "results": [{
        "types": ["postal_code"],
        "formatted_address": "Kumily, Kerala 685509, India",
        "address_components": [{"long_name": "685509", "types": ["postal_code"]},
                               {"long_name": "Kerala", "types": ["administrative_area_level_1"]}],
        "geometry": {"location": {"lat": 9.6051234, "lng": 77.1649876},
                     "bounds": {"northeast": {"lat": 9.66, "lng": 77.22},
                                "southwest": {"lat": 9.55, "lng": 77.11}}},
    }],
}


def test_reads_the_middle_and_size_of_the_area():
    r = gs.parse_geocode(KUMILY, "685509")
    assert (r["lat"], r["lng"]) == (9.60512, 77.16499)
    assert r["place"] == "Kumily, Kerala 685509, India"
    assert 14 < r["sizeKm"] < 18  # corner to corner of the box


def test_unknown_or_wrong_answers_are_not_used():
    with pytest.raises(gs.PincodeNotFound):
        gs.parse_geocode({"status": "ZERO_RESULTS", "results": []}, "685590")
    other_pin = {"status": "OK", "results": [{**KUMILY["results"][0],
                 "address_components": [{"long_name": "685501", "types": ["postal_code"]}]}]}
    with pytest.raises(gs.PincodeNotFound):
        gs.parse_geocode(other_pin, "685509")
    outside = {"status": "OK", "results": [{**KUMILY["results"][0],
               "geometry": {"location": {"lat": 51.5, "lng": -0.1}}}]}
    with pytest.raises(gs.PincodeNotFound):
        gs.parse_geocode(outside, "685509")
    with pytest.raises(gs.GeoNotConfigured):
        gs.parse_geocode({"status": "REQUEST_DENIED", "error_message": "API not enabled"}, "685509")
    with pytest.raises(gs.GeoSourceError):
        gs.parse_geocode({"status": "OVER_QUERY_LIMIT"}, "685509")


def test_pin_and_india_checks():
    assert gs.valid_pincode("685509")
    assert not gs.valid_pincode("085509") and not gs.valid_pincode("68550") and not gs.valid_pincode("68550a")
    assert gs.in_india(9.6, 77.16) and not gs.in_india(77.16, 9.6)


@pytest_asyncio.fixture
async def clean_geo():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_session_factory() as s:
        await s.execute(delete(PincodeLocation))
        await s.commit()
    yield
    async with async_session_factory() as s:
        await s.execute(delete(PincodeLocation))
        await s.commit()


async def test_each_pin_code_is_looked_up_once(clean_geo):
    calls = []

    async def fake(pin):
        calls.append(pin)
        return KUMILY

    for _ in range(2):
        async with async_session_factory() as s:
            r = await gs.pincode_location(s, "685509", fetcher=fake)
            await s.commit()
    assert calls == ["685509"]
    assert r["approximate"] is True and r["source"] == "pincode" and r["lat"] == 9.60512


async def test_api(clean_geo, monkeypatch):
    async def fake(pin):
        return KUMILY if pin == "685509" else {"status": "ZERO_RESULTS", "results": []}

    monkeypatch.setattr(gs, "fetch_geocode", fake)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        ok = await c.get("/api/v1/geo/pincode/685509")
        missing = await c.get("/api/v1/geo/pincode/685590")
        bad = await c.get("/api/v1/geo/pincode/12ab56")
    assert ok.status_code == 200 and ok.json()["lng"] == 77.16499
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "pincode_not_found"
    assert bad.status_code == 422


async def test_api_without_a_key_says_so(clean_geo, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_MAPS_API_KEY", None)
    monkeypatch.setattr(settings, "GOOGLE_WEATHER_API_KEY", None)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/geo/pincode/685509")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "geo_not_configured"
