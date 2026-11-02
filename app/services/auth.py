"""Firebase Authentication service for verifying farmer ID tokens."""
import logging
from typing import Optional
from fastapi import Depends, Header, HTTPException, status
import firebase_admin
from firebase_admin import auth as firebase_auth, credentials

from app.config import settings

logger = logging.getLogger(__name__)

# Initialize Firebase Admin SDK once if configured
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
            logger.info("Firebase Admin initialized with service account certificate.")
        elif settings.FIREBASE_PROJECT_ID:
            firebase_admin.initialize_app(options={"projectId": settings.FIREBASE_PROJECT_ID})
            logger.info("Firebase Admin initialized with Project ID %s", settings.FIREBASE_PROJECT_ID)
        else:
            # Application Default Credentials on Cloud Run
            firebase_admin.initialize_app()
            logger.info("Firebase Admin initialized with default credentials.")
        _firebase_initialized = True
    except Exception as e:
        logger.warning("Could not initialize Firebase Admin SDK: %s. Running in dev fallback mode.", e)


async def get_current_farmer_uid(
    authorization: Optional[str] = Header(None, description="Bearer <firebase_id_token>")
) -> str:
    """
    FastAPI dependency that extracts and validates the Firebase ID token.
    Returns the authenticated farmer's UID.
    """
    if not authorization:
        if settings.APP_ENV == "development":
            # Permitted for local development/testing without live Firebase keys
            return "test_farmer_1"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header missing.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header format. Expected 'Bearer <token>'.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # In dev environment, handle test tokens
    if settings.APP_ENV == "development" and token.startswith("test_token_"):
        return token.replace("test_token_", "")
    if settings.APP_ENV == "development" and token == "test_farmer_1":
        return "test_farmer_1"

    # Verify with Firebase Auth
    init_firebase_admin()
    try:
        decoded_token = firebase_auth.verify_id_token(token)
        uid = decoded_token.get("uid")
        if not uid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token: missing uid.",
            )
        return uid
    except Exception as e:
        logger.error("Firebase ID token verification failed: %s", e)
        if settings.APP_ENV == "development":
            # Graceful fallback in dev mode if offline
            logger.warning("Falling back to dev test_farmer_1 in development mode.")
            return "test_farmer_1"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token verification failed: {str(e)}",
            headers={"WWW-Authenticate": "Bearer"},
        )
