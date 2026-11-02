"""Voice AI extraction router. Pure analysis pipeline (STT + Gemini); never writes to database."""
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.models.schemas import VoiceExpenseExtractionResponse
from app.services.auth import get_current_farmer_uid
from app.services.gemini_service import GeminiExpenseExtractor
from app.services.speech_service import SpeechService

router = APIRouter(prefix="/voice", tags=["Voice AI Extraction"])

speech_service = SpeechService()
gemini_extractor = GeminiExpenseExtractor()


@router.post(
    "/extract-expense",
    response_model=VoiceExpenseExtractionResponse,
    summary="Extract structured expense items from farmer speech (STT + Gemini Flash)",
)
async def extract_voice_expense(
    audio_file: Optional[UploadFile] = File(None, description="Recorded audio file (.m4a, .wav, .aac)"),
    transcript_text: Optional[str] = Form(None, description="Direct text input for testing or client-side STT"),
    language_hint: Optional[str] = Form("ml-IN", description="Language hint: ml-IN, ta-IN, or en-IN"),
    farmer_uid: str = Depends(get_current_farmer_uid),
):
    """
    Analyzes farmer speech using Google Cloud Speech-to-Text V2 and Gemini 1.5 Flash.
    Strict Financial Safety Rule: This endpoint NEVER inserts or modifies database records.
    It returns candidate structured expenses for the farmer to review and confirm on device.
    """
    if not audio_file and not transcript_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either an audio_file or transcript_text must be provided.",
        )

    # 1. Speech Recognition (if audio is uploaded)
    if audio_file:
        audio_bytes = await audio_file.read()
        if len(audio_bytes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded audio file is empty.",
            )
        transcript, detected_lang, confidence = await speech_service.transcribe_audio(
            audio_bytes=audio_bytes,
            language_hint=language_hint,
        )
    else:
        transcript = transcript_text.strip()
        detected_lang = language_hint or "ml-IN"

    if not transcript:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Could not detect speech in audio recording. Please speak clearly and try again.",
        )

    # 2. Gemini Flash Entity & Intent Extraction
    result = await gemini_extractor.extract_expenses(
        transcript=transcript,
        detected_language=detected_lang,
    )

    return result
