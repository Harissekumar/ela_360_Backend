"""Tests for Pydantic schema validation and business logic rules."""
from datetime import date
import pytest
from pydantic import ValidationError

from app.models.schemas import (
    CATEGORY_METADATA,
    CreateTransactionRequest,
    ExpenseCategoryEnum,
    ExtractedExpenseItem,
)


def test_expense_categories_has_all_nine_canonical_types():
    expected_categories = {
        "fertilizer",
        "spraying",
        "sprayingLabour",
        "farmLabour",
        "pickingLabour",
        "drying",
        "transport",
        "tools",
        "other",
    }
    actual_categories = {c.value for c in ExpenseCategoryEnum}
    assert actual_categories == expected_categories
    assert len(CATEGORY_METADATA) == 9


def test_extracted_expense_item_valid():
    item = ExtractedExpenseItem(
        amount=1500.0,
        category=ExpenseCategoryEnum.spraying,
        category_label="Plant Protection",
        description="Confidor spray for capsule borer",
        activity_date=date(2026, 11, 2),
        confidence=0.95,
        requires_manual_amount=False,
    )
    assert item.amount == 1500.0
    assert item.category == ExpenseCategoryEnum.spraying
    assert not item.requires_manual_amount


def test_extracted_expense_item_negative_amount_fails():
    with pytest.raises(ValidationError):
        ExtractedExpenseItem(
            amount=-100.0,
            category=ExpenseCategoryEnum.fertilizer,
            category_label="Fertilizer",
            description="Bad negative amount",
            confidence=0.9,
        )


def test_missing_amount_flags_manual_entry():
    item = ExtractedExpenseItem(
        amount=None,
        category=ExpenseCategoryEnum.farmLabour,
        category_label="Farm labour",
        description="Weeding work done yesterday",
        confidence=0.6,
        requires_manual_amount=True,
    )
    assert item.amount is None
    assert item.requires_manual_amount is True


def test_create_transaction_request_requires_idempotency_key():
    with pytest.raises(ValidationError):
        CreateTransactionRequest(
            idempotency_key="short",  # min length is 8
            amount=1000.0,
            category=ExpenseCategoryEnum.fertilizer,
            activity_date=date.today(),
        )
