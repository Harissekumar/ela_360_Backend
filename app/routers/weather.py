"""Farm weather endpoint backed by Open-Meteo (free) + Google Weather API (optional)."""
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.services import weather_service
from app.services.auth import get_current_farmer_uid

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/weather", tags=["Weather"])


@router.get("/farm")
async def farm_weather(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    session: AsyncSession = Depends(get_db_session),
    _uid: str = Depends(get_current_farmer_uid),
):
    try:
        return await weather_service.farm_weather(
            session, lat, lng,
            now=datetime.now(timezone.utc),
            fetcher=weather_service.fetch_google,
        )
    except weather_service.WeatherSourceError as exc:
        logger.error("weather: source error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "weather_unavailable", "message": "Weather couldn't be fetched right now."},
        ) from exc
    except Exception as exc:
        logger.error("weather: unexpected error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "weather_unavailable", "message": "Weather couldn't be fetched right now."},
        ) from exc
