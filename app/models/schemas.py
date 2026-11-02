"""Pydantic models and schemas for Ela 360 Voice AI Expense Tracking."""
from datetime import date, datetime
from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


class ExpenseCategoryEnum(str, Enum):
    """The 9 canonical expense categories used across Ela 360."""
    fertilizer = "fertilizer"
    spraying = "spraying"
    sprayingLabour = "sprayingLabour"
    farmLabour = "farmLabour"
    pickingLabour = "pickingLabour"
    drying = "drying"
    transport = "transport"
    tools = "tools"
    other = "other"


# Friendly display labels and multilingual mappings
CATEGORY_METADATA = {
    ExpenseCategoryEnum.fertilizer: {
        "label": "Fertilizer",
        "malayalam": "വളം",
        "tamil": "உரம்",
    },
    ExpenseCategoryEnum.spraying: {
        "label": "Plant Protection",
        "malayalam": "മരുന്ന് വാങ്ങിയത്",
        "tamil": "மருந்து வாங்கியது",
    },
    ExpenseCategoryEnum.sprayingLabour: {
        "label": "Plant Protection Labour",
        "malayalam": "സ്പ്രേയിംഗ് കൂലി",
        "tamil": "மருந்து தெளிப்பு கூலி",
    },
    ExpenseCategoryEnum.farmLabour: {
        "label": "Farm labour",
        "malayalam": "തോട്ടം പണി കൂലി",
        "tamil": "பண்ணை வேலை கூலி",
    },
    ExpenseCategoryEnum.pickingLabour: {
        "label": "Picking labour",
        "malayalam": "വിളവെടുപ്പ് കൂലി",
        "tamil": "பறிப்பு கூலி",
    },
    ExpenseCategoryEnum.drying: {
        "label": "Drying & processing",
        "malayalam": "സംസ്കരണം / പുകപുര",
        "tamil": "பதப்படுத்துதல்",
    },
    ExpenseCategoryEnum.transport: {
        "label": "Transport",
        "malayalam": "വണ്ടി വാടക",
        "tamil": "போக்குவரத்து",
    },
    ExpenseCategoryEnum.tools: {
        "label": "Tools & repairs",
        "malayalam": "ഉപകരണങ്ങൾ",
        "tamil": "கருவிகள்",
    },
    ExpenseCategoryEnum.other: {
        "label": "Other",
        "malayalam": "മറ്റുള്ളവ",
        "tamil": "இதர செலவுகள்",
    },
}


class ExtractedExpenseItem(BaseModel):
    """A single structured expense item extracted by AI from voice input."""
    amount: Optional[float] = Field(
        None,
        description="Amount in INR. Must NEVER be fabricated if missing from audio."
    )
    category: ExpenseCategoryEnum = Field(
        ...,
        description="Strict category matching one of the 9 canonical categories."
    )
    category_label: str = Field(
        ...,
        description="Farmer-facing display label for the category."
    )
    description: str = Field(
        ...,
        description="Concise description of the specific activity/product."
    )
    activity_date: date = Field(
        default_factory=date.today,
        description="Date when expense occurred (default today if unspecified)."
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Extraction confidence score between 0.0 and 1.0."
    )
    requires_manual_amount: bool = Field(
        False,
        description="Set to true if amount could not be heard with high confidence."
    )
    quantity_units: Optional[str] = Field(
        None,
        description="Optional parsed quantity and unit (e.g. '2 bags', '3 labourers', '5 hours')."
    )

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and v < 0:
            raise ValueError("Expense amount cannot be negative")
        return v


class VoiceExpenseExtractionResponse(BaseModel):
    """Response returned to mobile client after STT + Gemini extraction."""
    success: bool
    raw_transcript: str = Field(
        ...,
        description="Verbatim speech transcript in original Malayalam, Tamil, or English."
    )
    detected_language: str = Field(
        ...,
        description="Detected BCP-47 language tag (e.g., 'ml-IN', 'ta-IN', 'en-IN')."
    )
    items: List[ExtractedExpenseItem] = Field(
        default_factory=list,
        description="Extracted expense items (can be multiple if farmer named more than one expense)."
    )
    has_voice_correction: bool = Field(
        False,
        description="True if the farmer corrected themselves during the recording."
    )
    message: Optional[str] = None


class CreateTransactionRequest(BaseModel):
    """Farmer-confirmed transaction submission request. Strict idempotency key required."""
    idempotency_key: str = Field(
        ...,
        min_length=8,
        description="Client-generated unique UUID to prevent double-billing or duplicate records on retry."
    )
    amount: float = Field(
        ...,
        gt=0,
        description="Final farmer-verified amount in INR."
    )
    category: ExpenseCategoryEnum
    activity_date: date
    notes: Optional[str] = None
    voice_note_url: Optional[str] = None
    source: str = Field("voice", description="Source of transaction (voice, manual, scan)")
    harvest_id: Optional[str] = None


class TransactionResponse(BaseModel):
    """Confirmed persisted transaction returned from backend."""
    id: str
    idempotency_key: str
    farmer_uid: str
    amount: float
    category: ExpenseCategoryEnum
    category_label: str
    activity_date: date
    created_at: datetime
    notes: Optional[str] = None
    voice_note_url: Optional[str] = None
    source: str
    status: str = Field("saved", description="saved or reversed")
    current_season_spent: float
    current_season_left: float
    undo_available_until: datetime


class UndoTransactionResponse(BaseModel):
    """Response when a farmer cancels or undos a recently saved transaction."""
    success: bool
    transaction_id: str
    status: str
    message: str
    reversed_at: datetime
