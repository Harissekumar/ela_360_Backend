"""SQLAlchemy model for the weather forecast cache (~2 km grid cell)."""
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, Text

from app.db.session import Base


def _utc_now():
    return datetime.now(timezone.utc)


class WeatherCache(Base):
    """One cached forecast per ~2 km grid cell (lat/lng rounded to 2 dp)."""
    __tablename__ = "weather_cache"

    lat_grid = Column(Float, primary_key=True)
    lng_grid = Column(Float, primary_key=True)
    fetched_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    data_json = Column(Text, nullable=False)
