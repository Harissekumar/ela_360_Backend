"""SQLAlchemy model for cardamom auction prices scraped from the Spices Board."""
from datetime import datetime, timezone

from sqlalchemy import Column, Date, DateTime, Float, Index, Integer, String, UniqueConstraint

from app.db.session import Base


def _utc_now():
    return datetime.now(timezone.utc)


class AuctionPrice(Base):
    __tablename__ = "auction_prices"
    __table_args__ = (
        UniqueConstraint("crop", "auction_date", "auctioneer", name="uq_auction_crop_date_auctioneer"),
        Index("ix_auction_prices_crop_date", "crop", "auction_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    crop = Column(String(64), nullable=False)
    auction_date = Column(Date, nullable=False)
    auctioneer = Column(String(255), nullable=False)
    lots = Column(Integer, nullable=True)
    qty_arrived_kg = Column(Float, nullable=True)
    qty_sold_kg = Column(Float, nullable=True)
    max_price = Column(Float, nullable=False)
    min_price = Column(Float, nullable=False)
    avg_price = Column(Float, nullable=False)
    fetched_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
