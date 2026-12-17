"""Pydantic schemas for the auth endpoints."""
from datetime import datetime
from typing import Literal
from pydantic import BaseModel


class SessionResponse(BaseModel):
    """Returned from POST /api/v1/auth/session."""
    id: str
    firebase_uid: str
    phone_number: str
    role: Literal["farmer", "ao", "admin"]
    status: Literal["active", "suspended"]
    is_new_user: bool
    created_at: datetime
    last_login_at: datetime


class MeResponse(BaseModel):
    """Returned from GET /api/v1/me."""
    id: str
    firebase_uid: str
    phone_number: str
    role: Literal["farmer", "ao", "admin"]
    status: Literal["active", "suspended"]
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime
