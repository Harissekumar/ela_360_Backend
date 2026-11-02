"""Tests for Voice AI extraction: Malayalam, Tamil, English, multi-expense, and corrections."""
from datetime import date, timedelta
import pytest

from app.models.schemas import ExpenseCategoryEnum
from app.services.gemini_service import GeminiExpenseExtractor


@pytest.mark.asyncio
async def test_single_expense_malayalam():
    extractor = GeminiExpenseExtractor()
    transcript = "1500 രൂപ കീടനാശിനി വാങ്ങാൻ ചെലവായി"
    res = await extractor.extract_expenses(transcript, detected_language="ml-IN")

    assert res.success is True
    assert len(res.items) == 1
    item = res.items[0]
    assert item.amount == 1500.0
    assert item.category == ExpenseCategoryEnum.spraying
    assert item.category_label == "Plant Protection"
    assert not item.requires_manual_amount


@pytest.mark.asyncio
async def test_single_expense_tamil():
    extractor = GeminiExpenseExtractor()
    transcript = "2000 ரூபாய் உரம் வாங்கினேன்"
    res = await extractor.extract_expenses(transcript, detected_language="ta-IN")

    assert res.success is True
    assert len(res.items) == 1
    item = res.items[0]
    assert item.amount == 2000.0
    assert item.category == ExpenseCategoryEnum.fertilizer
    assert item.category_label == "Fertilizer"


@pytest.mark.asyncio
async def test_multiple_expenses_in_single_utterance():
    extractor = GeminiExpenseExtractor()
    transcript = "2500 രൂപ Factamfos വളം വാങ്ങിയതും പിന്നെ 600 രൂപ സ്പ്രേയിംഗ് കൂലി കൊടുത്തതും"
    res = await extractor.extract_expenses(transcript, detected_language="ml-IN")

    assert res.success is True
    assert len(res.items) == 2
    # Item 1: Fertilizer
    assert res.items[0].amount == 2500.0
    assert res.items[0].category == ExpenseCategoryEnum.fertilizer
    # Item 2: Spraying Labour
    assert res.items[1].amount == 600.0
    assert res.items[1].category == ExpenseCategoryEnum.sprayingLabour


@pytest.mark.asyncio
async def test_spoken_voice_correction():
    extractor = GeminiExpenseExtractor()
    transcript = "500 രൂപ വളത്തിന്... അല്ല 750 രൂപ"
    res = await extractor.extract_expenses(transcript, detected_language="ml-IN")

    assert res.success is True
    assert res.has_voice_correction is True
    assert len(res.items) >= 1
    # Must pick the corrected amount 750, not 500
    assert res.items[0].amount == 750.0
    assert res.items[0].category == ExpenseCategoryEnum.fertilizer


@pytest.mark.asyncio
async def test_missing_amount_does_not_hallucinate():
    extractor = GeminiExpenseExtractor()
    transcript = "തോട്ടത്തിൽ മരുന്ന് അടിച്ചു"  # Spraying done on plantation, but no amount mentioned
    res = await extractor.extract_expenses(transcript, detected_language="ml-IN")

    assert res.success is True
    assert len(res.items) == 1
    item = res.items[0]
    assert item.amount is None
    assert item.requires_manual_amount is True
    assert item.category == ExpenseCategoryEnum.spraying


@pytest.mark.asyncio
async def test_yesterday_date_detection():
    extractor = GeminiExpenseExtractor()
    today = date(2026, 11, 2)
    transcript = "ഇന്നലെ 800 രൂപ തോട്ടം പണിക്ക് കൊടുത്തു"
    res = await extractor.extract_expenses(transcript, detected_language="ml-IN", today_date=today)

    assert res.success is True
    item = res.items[0]
    assert item.amount == 800.0
    assert item.category == ExpenseCategoryEnum.farmLabour
    assert item.activity_date == today - timedelta(days=1)
