"""Cardamom auction price endpoints."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_db_session
from app.services import price_service

router = APIRouter(prefix="/prices", tags=["Prices"])


@router.get("/cardamom/latest")
async def latest_price(session: AsyncSession = Depends(get_db_session)):
    data = await price_service.get_latest(session)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "no_prices_yet", "message": "No auction prices have been fetched yet."},
        )
    return data


@router.get("/cardamom/history")
async def price_history(
    days: int = Query(default=30, ge=1, le=1095),
    session: AsyncSession = Depends(get_db_session),
):
    return await price_service.get_history(session, days)


@router.post("/cardamom/refresh", status_code=status.HTTP_200_OK)
async def refresh_prices(session: AsyncSession = Depends(get_db_session)):
    if settings.APP_ENV != "development":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only available in development.")
    try:
        new, table_found = await price_service.fetch_and_store(session)
        return {"new": new, "tableFound": table_found}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "fetch_failed", "message": str(exc)},
        ) from exc
