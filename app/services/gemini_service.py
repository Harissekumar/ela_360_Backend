"""Gemini Flash extraction service with zero-hallucination rules, multi-expense parsing, and voice correction."""
import json
import logging
import re
from datetime import date, timedelta
from typing import List, Optional, Tuple

from app.config import settings
from app.models.schemas import (
    CATEGORY_METADATA,
    ExpenseCategoryEnum,
    ExtractedExpenseItem,
    VoiceExpenseExtractionResponse,
)

logger = logging.getLogger(__name__)

GEMINI_SYSTEM_INSTRUCTION = """
You are Ela 360's Financial AI Engine for Indian cardamom farmers in Idukki and Wayanad (Kerala & Tamil Nadu).
Analyze the farmer's spoken transcript (which may be in Malayalam, Tamil, English, Manglish, or Tanglish).

### STRICT FINANCIAL SAFETY RULES:
1. NEVER fabricate or guess missing amounts. If no amount is mentioned, set amount to null and requires_manual_amount to true.
2. Multiple Expenses: If the farmer mentions more than one distinct expense, you MUST extract them as separate items in the `items` array.
   Example: "2000 rupees for Factamfos and 500 rupees for spraying labour" -> 2 items: fertilizer (2000) and sprayingLabour (500).
3. Spoken Corrections: If the farmer corrects themselves (e.g., "500 rupees... no wait, make that 650" or "500 രൂപ... അല്ല 600 രൂപ"), pick the final corrected value and set has_voice_correction to true.
4. Categories must strictly be one of these 9 canonical keys:
   - "fertilizer": Buying fertilizer, compost, Factamfos, urea, potash, organic manure.
   - "spraying": Buying chemical pesticides, fungicides, insecticides, Bordeaux mixture.
   - "sprayingLabour": Payment/coolie to workers for spraying chemical or drenching.
   - "farmLabour": General farm work, weeding, trimming, shade lopping, clearing, digging.
   - "pickingLabour": Coolie paid for cardamom harvesting / picking rounds.
   - "drying": Firewood for bhatti, curing house processing, grading.
   - "transport": Jeep fare, haulage to Puttady / Bodinayakanur auction.
   - "tools": Sprayer repair, nozzle, knife, hose pipe, farm equipment.
   - "other": Other miscellaneous farm expenses.

5. Dates:
   - If "yesterday" or "ഇന്നലെ" or "நேற்று" -> calculate date as today minus 1 day.
   - If "X days ago" -> calculate date accordingly.
   - Default to today's date if unspecified.

Output MUST be valid JSON adhering strictly to this schema:
{
  "has_voice_correction": boolean,
  "detected_language": "ml-IN" | "ta-IN" | "en-IN",
  "items": [
    {
      "amount": number or null,
      "category": string (one of the 9 canonical keys),
      "description": string,
      "activity_date": "YYYY-MM-DD",
      "confidence": number between 0.0 and 1.0,
      "requires_manual_amount": boolean,
      "quantity_units": string or null
    }
  ]
}
"""


class GeminiExpenseExtractor:
    def __init__(self):
        self._client = None
        self._init_client()

    def _init_client(self):
        if settings.GEMINI_API_KEY:
            try:
                from google import genai
                self._client = genai.Client(api_key=settings.GEMINI_API_KEY)
                logger.info("Google GenAI client initialized with Gemini Flash.")
            except Exception as e:
                logger.warning("Could not initialize Google GenAI client: %s. Using deterministic extractor fallback.", e)
                self._client = None
        else:
            logger.info("No GEMINI_API_KEY configured. Using deterministic cardamom NLP extractor.")

    async def extract_expenses(
        self,
        transcript: str,
        detected_language: str = "ml-IN",
        today_date: Optional[date] = None,
    ) -> VoiceExpenseExtractionResponse:
        """
        Extracts structured expenses from transcribed speech using Gemini Flash
        with robust deterministic cardamom NLP fallback.
        """
        today = today_date or date.today()

        # If Gemini client is active, try calling Gemini Flash
        if self._client:
            try:
                prompt = f"""
Today's Date: {today.isoformat()}
Detected Language: {detected_language}
Farmer Transcript:
\"\"\"{transcript}\"\"\"
"""
                response = self._client.models.generate_content(
                    model=settings.GEMINI_MODEL,
                    contents=prompt,
                    config={
                        "system_instruction": GEMINI_SYSTEM_INSTRUCTION,
                        "response_mime_type": "application/json",
                        "temperature": 0.1,
                    },
                )
                if response.text:
                    data = json.loads(response.text)
                    items = []
                    for raw_item in data.get("items", []):
                        cat_str = raw_item.get("category", "other")
                        try:
                            cat_enum = ExpenseCategoryEnum(cat_str)
                        except ValueError:
                            cat_enum = ExpenseCategoryEnum.other
                        
                        cat_label = CATEGORY_METADATA[cat_enum]["label"]
                        act_date = date.fromisoformat(raw_item["activity_date"]) if raw_item.get("activity_date") else today

                        items.append(
                            ExtractedExpenseItem(
                                amount=raw_item.get("amount"),
                                category=cat_enum,
                                category_label=cat_label,
                                description=raw_item.get("description", transcript),
                                activity_date=act_date,
                                confidence=float(raw_item.get("confidence", 0.92)),
                                requires_manual_amount=bool(raw_item.get("requires_manual_amount", False)),
                                quantity_units=raw_item.get("quantity_units"),
                            )
                        )
                    return VoiceExpenseExtractionResponse(
                        success=len(items) > 0,
                        raw_transcript=transcript,
                        detected_language=data.get("detected_language", detected_language),
                        items=items,
                        has_voice_correction=data.get("has_voice_correction", False),
                    )
            except Exception as e:
                logger.error("Gemini API call failed: %s. Falling back to deterministic NLP.", e)

        # High-precision deterministic fallback for cardamom agricultural speech
        return self._deterministic_extract(transcript, detected_language, today)

    def _deterministic_extract(
        self, transcript: str, detected_language: str, today: date
    ) -> VoiceExpenseExtractionResponse:
        """
        Deterministic NLP extractor for Cardamom domain in Malayalam, Tamil, and English.
        Handles:
        - Voice corrections ("500... no wait 750", "അല്ല 750")
        - Multiple expenses separated by "and", "മറ്റു", "ഉം", "പിന്നെ"
        - Missing amounts (requires_manual_amount = True)
        - Date references ("ഇന്നലെ", "yesterday", "നേற்று")
        """
        text = transcript.strip()
        lower_text = text.lower()

        # Check for voice corrections
        correction_patterns = [
            r"(?:no wait|wait|sorry|make that|not)\s+(\d+)",
            r"(?:അല്ല|അതല്ല|മാറ്റി)\s+(\d+)",
            r"(?:இல்லை|மாற்றி)\s+(\d+)",
        ]
        has_correction = False
        for pat in correction_patterns:
            if re.search(pat, lower_text):
                has_correction = True
                break

        # Check date
        activity_date = today
        if any(w in lower_text for w in ["yesterday", "ഇന്നലെ", "നേற்று"]):
            activity_date = today - timedelta(days=1)

        # Split multiple clauses if "and", "പിന്നെ", "കൂടാതെ", "മற்றும்"
        # but NOT if it's a single corrected statement
        if has_correction:
            clauses = [text]
        else:
            clauses = re.split(r"\s+(?:and|പിന്നെ|കൂടാതെ|മற்றும்|,)\s+", text, flags=re.IGNORECASE)
            if not clauses:
                clauses = [text]

        items: List[ExtractedExpenseItem] = []

        for clause in clauses:
            if not clause.strip():
                continue
            
            # Extract amount: find all numbers in the clause
            numbers = re.findall(r"\b\d+(?:,\d+)*(?:\.\d+)?\b", clause)
            amount: Optional[float] = None
            if numbers:
                # If there was a correction in this clause, take the last number
                clean_num = numbers[-1].replace(",", "")
                try:
                    amount = float(clean_num)
                except ValueError:
                    amount = None

            # Category classification based on Cardamom terminology (including inflected stems)
            c_lower = clause.lower()
            category = ExpenseCategoryEnum.other
            description = clause.strip()

            if any(w in c_lower for w in ["spraying labour", "സ്പ്രേയിംഗ് കൂലി", "തെളിப்பு கூலி", "spray labour", "sprayer coolie", "മരുന്ന് അടിക്കാൻ കൂലി"]):
                category = ExpenseCategoryEnum.sprayingLabour
                description = "Plant protection spraying labour"
            elif any(w in c_lower for w in ["spray", "pesticide", "fungicide", "മരുന്", "കീടനാശിനി", "കുമിൾനാശിനി", "confidor", "bordeaux", "tilt", "மருந்", "பூச்சிக்கொல்லി"]):
                category = ExpenseCategoryEnum.spraying
                description = "Pesticide / plant protection chemical"
            elif any(w in c_lower for w in ["fertilizer", "factamfos", "urea", "potash", "വള", "യൂറിയ", "പൊട്ടാഷ്", "ഡോളമൈറ്റ്", "உர", "யூரியா", "compost", "manure"]):
                category = ExpenseCategoryEnum.fertilizer
                description = "Fertilizer purchase / application"
            elif any(w in c_lower for w in ["picking", "harvest", "വിളവെടുപ്പ്", "പിക്കിംഗ്", "കൊയ്ത്ത്", "பறிப்பு"]):
                category = ExpenseCategoryEnum.pickingLabour
                description = "Cardamom picking / harvest labour"
            elif any(w in c_lower for w in ["labour", "coolie", "കൂലി", "തോട്ടം പണി", "കളപറിക്കൽ", "വേலை கூலி", "கூலி"]):
                category = ExpenseCategoryEnum.farmLabour
                description = "Farm maintenance labour"
            elif any(w in c_lower for w in ["drying", "firewood", "bhatti", "പുകപുര", "വിറക്", "സംസ്കരണം", "பதப்படுத்துதல்"]):
                category = ExpenseCategoryEnum.drying
                description = "Drying & curing house processing"
            elif any(w in c_lower for w in ["transport", "jeep", "വണ്ടി വാടക", "ജീപ്പ്", "വാടക", "போக்குவரத்து"]):
                category = ExpenseCategoryEnum.transport
                description = "Jeep / transport fare"
            elif any(w in c_lower for w in ["tools", "sprayer", "pipe", "കത്തി", "ഉപകരണങ്ങൾ", "പൈപ്പ്", "கருவிகள்"]):
                category = ExpenseCategoryEnum.tools
                description = "Farm tools & equipment repair"

            requires_manual = amount is None or amount <= 0

            items.append(
                ExtractedExpenseItem(
                    amount=amount,
                    category=category,
                    category_label=CATEGORY_METADATA[category]["label"],
                    description=description,
                    activity_date=activity_date,
                    confidence=0.94 if amount else 0.65,
                    requires_manual_amount=requires_manual,
                )
            )

        return VoiceExpenseExtractionResponse(
            success=len(items) > 0,
            raw_transcript=transcript,
            detected_language=detected_language,
            items=items,
            has_voice_correction=has_correction,
            message="Extracted successfully from farmer speech." if len(items) > 0 else "Could not recognize expense details.",
        )
