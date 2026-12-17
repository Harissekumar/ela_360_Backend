"""PIN code → approximate farm location (Google Geocoding through our
backend; the key never reaches the app)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.services import geo_service as gs
from app.services.auth import get_current_farmer_uid

router = APIRouter(prefix="/geo", tags=["Location"])


@router.get("/pincode/{pincode}", summary="Approximate middle of an Indian PIN code area")
async def pincode_location(
    pincode: str,
    _uid: str = Depends(get_current_farmer_uid),
    session: AsyncSession = Depends(get_db_session),
):
    if not gs.valid_pincode(pincode):
        raise HTTPException(status_code=422, detail={
            "code": "bad_pincode", "message": "A PIN code has 6 digits and doesn't start with 0."})
    try:
        return await gs.pincode_location(session, pincode)
    except gs.PincodeNotFound:
        raise HTTPException(status_code=404, detail={
            "code": "pincode_not_found", "message": "This PIN code was not found."})
    except gs.GeoNotConfigured:
        raise HTTPException(status_code=503, detail={
            "code": "geo_not_configured", "message": "PIN code lookup is not set up on the server yet (no key, or the Geocoding API is not enabled for it)."})
    except gs.GeoSourceError:
        raise HTTPException(status_code=502, detail={
            "code": "geo_source_unreachable", "message": "Could not look up the PIN code. Please try again."})
