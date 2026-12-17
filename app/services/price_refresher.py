"""Background task that re-fetches auction prices on a timer."""
import asyncio
import logging

from app.config import settings
from app.db.session import async_session_factory
from app.services.price_service import fetch_and_store

logger = logging.getLogger(__name__)


async def run_forever():
    """Refresh prices every PRICE_REFRESH_MINUTES. Set to 0 to disable."""
    interval = settings.PRICE_REFRESH_MINUTES
    if interval <= 0:
        logger.info("price_refresher: disabled (PRICE_REFRESH_MINUTES=0)")
        return

    logger.info("price_refresher: will refresh every %d min", interval)
    while True:
        await _refresh_once()
        await asyncio.sleep(interval * 60)


async def _refresh_once():
    try:
        async with async_session_factory() as session:
            inserted, _ = await fetch_and_store(session)
            logger.info("price_refresher: refresh done, %d new rows", inserted)
    except Exception as exc:
        logger.error("price_refresher: refresh failed: %s", exc)
