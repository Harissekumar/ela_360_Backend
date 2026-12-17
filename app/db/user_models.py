"""SQLAlchemy ORM model for application users."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, String

from app.db.session import Base


def _utc_now():
    return datetime.now(timezone.utc)


class User(Base):
    """
    One row per Firebase UID. Created on the first successful login via
    POST /api/v1/auth/session and updated on every subsequent login.

    Role is set by the server only — the client can never self-assign a
    privileged role (ao, admin).
    """
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    firebase_uid = Column(String(128), unique=True, nullable=False, index=True)
    phone_number = Column(String(20), nullable=False)
    # farmer | ao | admin — only server code may elevate beyond "farmer"
    role = Column(String(32), nullable=False, default="farmer")
    # active | suspended
    status = Column(String(32), nullable=False, default="active")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)
    last_login_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
