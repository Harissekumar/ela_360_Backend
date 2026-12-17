"""Authentication endpoints: session creation and profile retrieval.

Two routers:
  auth_router  — prefix /auth  → POST /api/v1/auth/session
  me_router    — no prefix     → GET  /api/v1/me
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.db.user_models import User
from app.db.user_repository import UserRepository
from app.models.auth_schemas import MeResponse, SessionResponse
from app.services.auth import get_current_farmer_uid, get_verified_token_claims

router = APIRouter(prefix="/auth", tags=["Authentication"])
me_router = APIRouter(tags=["Authentication"])


# ---------------------------------------------------------------------------
# Shared helper — look up the DB user (used by /me and other protected routes)
# ---------------------------------------------------------------------------

async def _get_db_user(
    uid: str,
    session: AsyncSession,
) -> User:
    repo = UserRepository(session)
    user = await repo.get_by_firebase_uid(uid)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found. Call POST /auth/session first.",
        )
    return user


# ---------------------------------------------------------------------------
# POST /api/v1/auth/session
# ---------------------------------------------------------------------------

@router.post(
    "/session",
    response_model=SessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify Firebase ID token and create or retrieve the application user",
)
async def create_session(
    claims: dict = Depends(get_verified_token_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """
    Called once after a successful Firebase phone-OTP sign-in.

    - Verifies the Firebase ID token (via the dependency).
    - Upserts the `users` row (creates on first login, updates last_login_at on return).
    - Returns `is_new_user: true` for a first-time farmer so the app can
      route them to farm-setup onboarding.
    - Role is always server-assigned; the client cannot supply it.
    """
    uid: str = claims["uid"]
    phone_number: str = claims.get("phone_number", "")

    if not phone_number:
        # Defensively reject tokens that have no phone claim (e.g. email-auth
        # tokens accidentally sent to this endpoint).
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token does not carry a phone_number claim. "
                   "Only Firebase phone-auth tokens are accepted.",
        )

    repo = UserRepository(session)
    user, is_new = await repo.get_or_create(
        firebase_uid=uid,
        phone_number=phone_number,
    )

    if user.status == "suspended":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account suspended. Contact Ela 360 support.",
        )

    return SessionResponse(
        id=user.id,
        firebase_uid=user.firebase_uid,
        phone_number=user.phone_number,
        role=user.role,
        status=user.status,
        is_new_user=is_new,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


# ---------------------------------------------------------------------------
# GET /api/v1/me
# ---------------------------------------------------------------------------

@me_router.get(
    "/me",
    response_model=MeResponse,
    summary="Return the authenticated user's details, role and account status",
)
async def get_me(
    uid: str = Depends(get_current_farmer_uid),
    session: AsyncSession = Depends(get_db_session),
):
    """
    Returns the application-level user record for the caller.
    Can be polled on app startup to confirm the session is still valid and
    to retrieve the current role (useful after a role change by an admin).
    """
    user = await _get_db_user(uid, session)
    return MeResponse(
        id=user.id,
        firebase_uid=user.firebase_uid,
        phone_number=user.phone_number,
        role=user.role,
        status=user.status,
        created_at=user.created_at,
        updated_at=user.updated_at,
        last_login_at=user.last_login_at,
    )
