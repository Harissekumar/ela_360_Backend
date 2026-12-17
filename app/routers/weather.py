"""Farm weather endpoint backed by Open-Meteo (free, no API key required)."""
import logging
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from app.db.session import get_db_session
from app.services import weather_service
from app.services.auth import get_current_farmer_uid

router = APIRouter(prefix="/weather", tags=["Weather"])


@router.get("/farm")
async def farm_weather(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    session: AsyncSession = Depends(get_db_session),
    _uid: str = Depends(get_current_farmer_uid),
):
    try:
        return await weather_service.get_weather(lat, lng, session)
    except Exception as exc:
        logger.error("weather endpoint error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "weather_unavailable", "message": "Weather couldn't be fetched right now."},
        ) from exc
