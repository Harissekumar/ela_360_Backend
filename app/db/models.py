"""SQLAlchemy ORM models for financial transactions and idempotency tracking."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.db.session import Base


def utc_now():
    return datetime.now(timezone.utc)


class FinancialTransaction(Base):
    """
    Financial record ledger.
    Every farmer-confirmed expense or revenue is persisted here.
    The idempotency_key has a UNIQUE index to prevent any duplicate insertions.
    """
    __tablename__ = "financial_transactions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    idempotency_key = Column(String(128), unique=True, index=True, nullable=False)
    farmer_uid = Column(String(128), index=True, nullable=False)
    amount = Column(Float, nullable=False)
    category = Column(String(64), nullable=False)
    type = Column(String(32), default="expense", nullable=False)
    activity_date = Column(Date, nullable=False)
    notes = Column(Text, nullable=True)
    voice_note_url = Column(String(512), nullable=True)
    bill_photo_url = Column(String(512), nullable=True)
    bill_id = Column(String(128), nullable=True, index=True)  # SHA-256 of bill image
    source = Column(String(32), default="manual", nullable=False)
    status = Column(String(32), default="saved", nullable=False)  # "saved" | "reversed"
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    reversed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_farmer_activity_date", "farmer_uid", "activity_date"),
        Index("idx_farmer_status", "farmer_uid", "status"),
    )


class FarmerSeasonBalance(Base):
    """
    Rollup ledger balances for a farmer's season.
    Total money received, total money spent, and net money left.
    """
    __tablename__ = "farmer_season_balances"

    farmer_uid = Column(String(128), primary_key=True)
    total_spent = Column(Float, default=0.0, nullable=False)
    total_received = Column(Float, default=0.0, nullable=False)
    money_left = Column(Float, default=0.0, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class SavedBillPart(Base):
    """
    Server-side record of which bill category each farmer already saved.
    Mirrors SavedBillsStore on the phone but is authoritative on the server,
    so duplicate saves are blocked even when the app is reinstalled.
    """
    __tablename__ = "saved_bill_parts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    farmer_uid = Column(String(128), nullable=False)
    bill_id = Column(String(128), nullable=False)
    category = Column(String(64), nullable=False)
    saved_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("farmer_uid", "bill_id", "category",
                         name="uq_farmer_bill_category"),
    )
