"""Finds the approximate middle of an Indian PIN code area (Google
Geocoding API), for farms whose owner sets the location "From PIN code".

The answer is saved per PIN code, so each PIN code costs one Google call
ever. A PIN area in the hills can be 10 km or more across: the app always
marks such a location "Approximate".

The key is sent as a URL parameter (Geocoding needs it there), so httpx's
request logging is turned down to keep the key out of the logs.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.geo_models import PincodeLocation

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO line prints the URL (with key)

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
PIN_RE = re.compile(r"^[1-9][0-9]{5}$")

# India's outer box (with a little margin): anything outside is a wrong answer.
INDIA_LAT = (6.0, 37.5)
INDIA_LNG = (68.0, 97.5)


class GeoNotConfigured(Exception):
    pass


class PincodeNotFound(Exception):
    pass


class GeoSourceError(Exception):
    pass


def valid_pincode(pin: str) -> bool:
    return bool(PIN_RE.match(pin or ""))


def in_india(lat: float, lng: float) -> bool:
    return INDIA_LAT[0] <= lat <= INDIA_LAT[1] and INDIA_LNG[0] <= lng <= INDIA_LNG[1]


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def parse_geocode(data: dict, pin: str) -> dict:
    """Google's answer → {lat, lng, place, sizeKm}; raises PincodeNotFound."""
    status = data.get("status")
    if status == "ZERO_RESULTS":
        raise PincodeNotFound(pin)
    if status == "REQUEST_DENIED":
        # Key missing the Geocoding API, or restricted against it.
        raise GeoNotConfigured(f"Google Geocoding: REQUEST_DENIED {str(data.get('error_message', ''))[:150]}")
    if status != "OK":
        raise GeoSourceError(f"Google Geocoding: {status} {str(data.get('error_message', ''))[:150]}")
    for r in data.get("results") or []:
        if "postal_code" not in (r.get("types") or []):
            continue
        codes = [c.get("long_name") for c in r.get("address_components") or []
                 if "postal_code" in (c.get("types") or [])]
        if pin not in codes:
            continue
        loc = (r.get("geometry") or {}).get("location") or {}
        lat, lng = loc.get("lat"), loc.get("lng")
        if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)) or not in_india(lat, lng):
            continue
        size = None
        box = (r.get("geometry") or {}).get("bounds") or (r.get("geometry") or {}).get("viewport")
        if box and "northeast" in box and "southwest" in box:
            ne, sw = box["northeast"], box["southwest"]
            size = round(distance_km(ne["lat"], ne["lng"], sw["lat"], sw["lng"]), 1)
        return {"lat": round(lat, 5), "lng": round(lng, 5),
                "place": (r.get("formatted_address") or "")[:200] or None, "sizeKm": size}
    raise PincodeNotFound(pin)


Fetcher = Callable[[str], Awaitable[dict]]


async def fetch_geocode(pin: str) -> dict:
    import httpx

    key = settings.GOOGLE_MAPS_API_KEY or settings.GOOGLE_WEATHER_API_KEY
    if not key:
        raise GeoNotConfigured()
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(GEOCODE_URL, params={
            "components": f"postal_code:{pin}|country:IN", "key": key, "language": "en"})
    if r.status_code != 200:
        raise GeoSourceError(f"Google Geocoding: HTTP {r.status_code}")
    return r.json()


async def pincode_location(session: AsyncSession, pin: str,
                           fetcher: Optional[Fetcher] = None) -> dict:
    row = await session.get(PincodeLocation, pin)
    if row is None:
        try:
            found = parse_geocode(await (fetcher or fetch_geocode)(pin), pin)
        except PincodeNotFound:
            raise
        except (GeoNotConfigured, GeoSourceError) as e:
            # Shown in the backend window so the cause is visible (no key in it).
            logger.warning("PIN code lookup failed for %s: %s", pin, e or type(e).__name__)
            raise
        except Exception as e:  # network
            logger.warning("PIN code lookup failed for %s: %s", pin, e)
            raise GeoSourceError(str(e)[:200]) from e
        row = PincodeLocation(pincode=pin, lat=found["lat"], lng=found["lng"],
                              place=found["place"], size_km=found["sizeKm"])
        session.add(row)
        await session.flush()
    return {"pincode": pin, "lat": row.lat, "lng": row.lng, "place": row.place,
            "sizeKm": row.size_km, "approximate": True, "source": "pincode"}
