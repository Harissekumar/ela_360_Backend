"""Financial transactions API router with strict idempotency and undo support."""
from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.repository import TransactionRepository
from app.db.session import get_db_session
from app.models.schemas import (
    CATEGORY_METADATA,
    CreateTransactionRequest,
    ExpenseCategoryEnum,
    TransactionResponse,
    UndoTransactionResponse,
)
from app.services.auth import get_current_farmer_uid

router = APIRouter(prefix="/transactions", tags=["Financial Transactions"])


@router.post(
    "",
    response_model=TransactionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save farmer-confirmed financial transaction (Idempotent)",
)
async def create_transaction(
    request: CreateTransactionRequest,
    farmer_uid: str = Depends(get_current_farmer_uid),
    session: AsyncSession = Depends(get_db_session),
):
    """
    Saves an expense transaction confirmed by the farmer.
    Guarantees idempotency via unique `idempotency_key`. If the same key is submitted again
    (e.g., mobile retry after spotty signal), returns the existing transaction without duplicating.
    """
    repo = TransactionRepository(session)
    tx, is_duplicate = await repo.create_idempotent_transaction(
        farmer_uid=farmer_uid,
        request=request,
    )
    
    balance = await repo.get_or_create_season_balance(farmer_uid)
    category_enum = ExpenseCategoryEnum(tx.category)
    cat_meta = CATEGORY_METADATA.get(category_enum, {"label": tx.category})

    undo_limit = tx.created_at + timedelta(minutes=settings.UNDO_WINDOW_MINUTES)

    return TransactionResponse(
        id=tx.id,
        idempotency_key=tx.idempotency_key,
        farmer_uid=tx.farmer_uid,
        amount=tx.amount,
        category=category_enum,
        category_label=cat_meta["label"],
        activity_date=tx.activity_date,
        created_at=tx.created_at,
        notes=tx.notes,
        voice_note_url=tx.voice_note_url,
        source=tx.source,
        status=tx.status,
        current_season_spent=balance.total_spent,
        current_season_left=balance.money_left,
        undo_available_until=undo_limit,
    )


@router.post(
    "/{transaction_id}/undo",
    response_model=UndoTransactionResponse,
    summary="Undo / reverse a recently saved transaction",
)
async def undo_transaction(
    transaction_id: str,
    farmer_uid: str = Depends(get_current_farmer_uid),
    session: AsyncSession = Depends(get_db_session),
):
    """
    Allows a farmer to reverse an accidental transaction within the configured undo window (10 mins).
    """
    repo = TransactionRepository(session)
    tx, err = await repo.reverse_transaction(
        transaction_id=transaction_id,
        farmer_uid=farmer_uid,
    )
    if err or not tx:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=err or "Could not reverse transaction.",
        )

    return UndoTransactionResponse(
        success=True,
        transaction_id=tx.id,
        status="reversed",
        message="Transaction has been successfully reversed. Farm balances updated.",
        reversed_at=tx.reversed_at,
    )


@router.get(
    "/balance",
    summary="Get current farm money balances for the season",
)
async def get_balance(
    farmer_uid: str = Depends(get_current_farmer_uid),
    session: AsyncSession = Depends(get_db_session),
):
    """Returns total spent, total received, and money left for the farmer."""
    repo = TransactionRepository(session)
    balance = await repo.get_or_create_season_balance(farmer_uid)
    return {
        "farmer_uid": farmer_uid,
        "total_spent": balance.total_spent,
        "total_received": balance.total_received,
        "money_left": balance.money_left,
        "updated_at": balance.updated_at,
    }
