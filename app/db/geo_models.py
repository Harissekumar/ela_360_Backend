"""PIN code → approximate location, saved once per PIN code.

Used when a farmer sets the farm location "From PIN code". Only public
place data (the middle of a postal area), never a farm's own location.
"""
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, String

from app.db.session import Base


def _utc_now():
    return datetime.now(timezone.utc)


class PincodeLocation(Base):
    __tablename__ = "pincode_locations"

    pincode = Column(String(6), primary_key=True)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    # e.g. "Kumily, Kerala 685509, India" (as Google writes it)
    place = Column(String(200), nullable=True)
    # Roughly how big the PIN area is (km across), from Google's box.
    size_km = Column(Float, nullable=True)
    source = Column(String(32), nullable=False, default="google_geocoding")
    fetched_at = Column(DateTime(timezone=True), default=_utc_now, nullable=False)
