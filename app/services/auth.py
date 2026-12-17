"""Firebase Authentication service for verifying ID tokens and enforcing roles."""
import logging
from typing import Optional
from fastapi import Depends, Header, HTTPException, status
import firebase_admin
from firebase_admin import auth as firebase_auth, credentials

from app.config import settings

logger = logging.getLogger(__name__)

_firebase_initialized = False


def init_firebase_admin():
    global _firebase_initialized
    if _firebase_initialized or len(firebase_admin._apps) > 0:
        _firebase_initialized = True
        return

    try:
        if settings.FIREBASE_CREDENTIALS_PATH:
            cred = credentials.Certificate(settings.FIREBASE_CREDENTIALS_PATH)
            firebase_admin.initialize_app(cred)
            logger.info("Firebase Admin initialised with service account certificate.")
        elif settings.FIREBASE_PROJECT_ID:
            firebase_admin.initialize_app(options={"projectId": settings.FIREBASE_PROJECT_ID})
            logger.info("Firebase Admin initialised with project ID %s", settings.FIREBASE_PROJECT_ID)
        else:
            firebase_admin.initialize_app()
            logger.info("Firebase Admin initialised with default credentials.")
        _firebase_initialized = True
    except Exception as exc:
        logger.warning(
            "Could not initialise Firebase Admin SDK: %s. Running in dev fallback mode.", exc
        )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _verify_token_or_raise(token: str) -> dict:
    """
    Verify a Firebase ID token and return the decoded claims.
    Raises HTTP 401 on failure. Never used in dev fallback paths.
    """
    init_firebase_admin()
    try:
        decoded = firebase_auth.verify_id_token(token)
        if not decoded.get("uid"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token: missing uid.",
            )
        return decoded
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Firebase token verification failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token verification failed: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _parse_bearer(authorization: Optional[str]) -> Optional[str]:
    """Extract the raw token from 'Bearer <token>', or None if header is absent/malformed."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header. Expected 'Bearer <token>'.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


# ---------------------------------------------------------------------------
# Public FastAPI dependencies
# ---------------------------------------------------------------------------

async def get_current_farmer_uid(
    authorization: Optional[str] = Header(None, description="Bearer <firebase_id_token>"),
) -> str:
    """
    Returns the authenticated farmer UID.
    In development, missing / test tokens fall back gracefully so the backend
    can be exercised without a live Firebase project.
    """
    token = _parse_bearer(authorization)

    if not token:
        if settings.APP_ENV == "development":
            return "test_farmer_1"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header missing.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Dev short-circuit tokens (test suite / local curl)
    if settings.APP_ENV == "development":
        if token.startswith("test_token_"):
            return token.replace("test_token_", "")
        if token == "test_farmer_1":
            return "test_farmer_1"

    try:
        decoded = _verify_token_or_raise(token)
        return decoded["uid"]
    except HTTPException:
        if settings.APP_ENV == "development":
            logger.warning("Token verification failed; falling back to test_farmer_1 in dev.")
            return "test_farmer_1"
        raise


async def get_verified_token_claims(
    authorization: Optional[str] = Header(None, description="Bearer <firebase_id_token>"),
) -> dict:
    """
    Returns the full decoded Firebase token claims dict.
    Keys always present: uid, phone_number (may be empty string in dev).
    Used by the auth session endpoint which needs the phone number.
    """
    token = _parse_bearer(authorization)

    if not token:
        if settings.APP_ENV == "development":
            return {"uid": "test_farmer_1", "phone_number": "+919876543210"}
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header missing.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Dev short-circuit
    if settings.APP_ENV == "development":
        if token.startswith("test_token_"):
            uid = token.replace("test_token_", "")
            return {"uid": uid, "phone_number": "+919876543210"}
        if token == "test_farmer_1":
            return {"uid": "test_farmer_1", "phone_number": "+919876543210"}

    try:
        decoded = _verify_token_or_raise(token)
        # Firebase puts the phone number in the `phone_number` claim for
        # phone-auth tokens. Fall back to empty string if absent (should not
        # happen in production phone flows).
        decoded.setdefault("phone_number", "")
        return decoded
    except HTTPException:
        if settings.APP_ENV == "development":
            logger.warning("Token verification failed; using dev fallback claims.")
            return {"uid": "test_farmer_1", "phone_number": "+919876543210"}
        raise


def require_roles(*allowed_roles: str):
    """
    Dependency factory that enforces role-based access control.
    Usage: Depends(require_roles("admin", "ao"))
    The DB user object must be injected via get_current_db_user first;
    combine in a chain dependency — see routers/auth.py for the pattern.
    """
    async def _check(role: str) -> str:
        if role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required role: {' or '.join(allowed_roles)}.",
            )
        return role
    return _check
