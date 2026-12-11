"""Scan a Bill: reads a bill photo and returns candidate details.

Read-only: the farmer reviews the details in the app and saves through the
normal expense flow. This endpoint never writes to the database.
"""
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.models.bill_schemas import BillExtractionResponse
from app.services.auth import get_current_farmer_uid
from app.services.bill_service import (
    BillReadingFailed,
    BillReadingNotConfigured,
    GeminiBillExtractor,
)

router = APIRouter(prefix="/bills", tags=["Scan a Bill"])

MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}

_extractor: Optional[GeminiBillExtractor] = None


def get_bill_extractor() -> GeminiBillExtractor:
    global _extractor
    if _extractor is None:
        _extractor = GeminiBillExtractor()
    return _extractor


def _mime_type(upload: UploadFile, data: bytes) -> str:
    declared = (upload.content_type or "").lower()
    if declared in ALLOWED_TYPES:
        return declared
    # Some phones send application/octet-stream: recognise the common formats.
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise HTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        detail={"code": "unsupported_image", "message": "Send a JPEG, PNG or WebP photo."},
    )


@router.post(
    "/extract",
    response_model=BillExtractionResponse,
    response_model_by_alias=True,
    summary="Read a bill photo with Gemini Flash. Never writes to the database.",
)
async def extract_bill(
    image: UploadFile = File(..., description="Photo of the bill"),
    farmer_uid: str = Depends(get_current_farmer_uid),
    extractor: GeminiBillExtractor = Depends(get_bill_extractor),
):
    data = await image.read()
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "empty_image", "message": "The photo is empty."},
        )
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "image_too_large", "message": "The photo is larger than 8 MB."},
        )
    mime = _mime_type(image, data)
    try:
        return await extractor.extract(data, mime)
    except BillReadingNotConfigured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "bill_reading_not_configured",
                "message": "Bill reading is not set up on the server (GEMINI_API_KEY missing).",
            },
        )
    except BillReadingFailed:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "bill_reading_failed", "message": "Could not read the bill. Try again."},
        )
