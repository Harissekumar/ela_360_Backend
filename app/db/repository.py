"""Data repository handling idempotent transactions and balance updates."""
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import FinancialTransaction, FarmerSeasonBalance
from app.models.schemas import CreateTransactionRequest, ExpenseCategoryEnum


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TransactionRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_idempotency_key(
        self, idempotency_key: str, farmer_uid: str
    ) -> Optional[FinancialTransaction]:
        """Look up an existing transaction by idempotency key and farmer uid."""
        stmt = select(FinancialTransaction).where(
            FinancialTransaction.idempotency_key == idempotency_key,
            FinancialTransaction.farmer_uid == farmer_uid,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id(
        self, transaction_id: str, farmer_uid: str
    ) -> Optional[FinancialTransaction]:
        """Look up transaction by id and farmer uid."""
        stmt = select(FinancialTransaction).where(
            FinancialTransaction.id == transaction_id,
            FinancialTransaction.farmer_uid == farmer_uid,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_or_create_season_balance(
        self, farmer_uid: str
    ) -> FarmerSeasonBalance:
        """Fetch or initialize the farmer's balance ledger."""
        stmt = select(FarmerSeasonBalance).where(
            FarmerSeasonBalance.farmer_uid == farmer_uid
        )
        result = await self.session.execute(stmt)
        balance = result.scalar_one_or_none()
        if not balance:
            balance = FarmerSeasonBalance(
                farmer_uid=farmer_uid,
                total_spent=0.0,
                total_received=0.0,
                money_left=0.0,
            )
            self.session.add(balance)
            await self.session.flush()
        return balance

    async def create_idempotent_transaction(
        self,
        farmer_uid: str,
        request: CreateTransactionRequest,
    ) -> Tuple[FinancialTransaction, bool]:
        """
        Creates a financial transaction idempotently.
        Returns (transaction, is_duplicate).
        If idempotency key already exists, returns the existing record immediately.
        """
        existing = await self.get_by_idempotency_key(
            request.idempotency_key, farmer_uid
        )
        if existing:
            return existing, True

        # Create new ledger entry
        tx = FinancialTransaction(
            id=str(uuid.uuid4()),
            idempotency_key=request.idempotency_key,
            farmer_uid=farmer_uid,
            amount=request.amount,
            category=request.category.value,
            type="expense",
            activity_date=request.activity_date,
            notes=request.notes,
            voice_note_url=request.voice_note_url,
            source=request.source,
            status="saved",
            created_at=utc_now(),
        )
        self.session.add(tx)

        # Update farmer's season balance atomically
        balance = await self.get_or_create_season_balance(farmer_uid)
        balance.total_spent += request.amount
        balance.money_left = balance.total_received - balance.total_spent
        balance.updated_at = utc_now()

        await self.session.flush()
        return tx, False

    async def reverse_transaction(
        self,
        transaction_id: str,
        farmer_uid: str,
    ) -> Tuple[Optional[FinancialTransaction], Optional[str]]:
        """
        Reverses/undos a transaction if it was created within the undo window.
        Returns (reversed_transaction, error_message).
        """
        tx = await self.get_by_id(transaction_id, farmer_uid)
        if not tx:
            return None, "Transaction not found."

        if tx.status == "reversed":
            return tx, "Transaction has already been reversed."

        # Check undo window
        now = utc_now()
        # Handle timezone compatibility
        tx_created = tx.created_at if tx.created_at.tzinfo else tx.created_at.replace(tzinfo=timezone.utc)
        if now > (tx_created + timedelta(minutes=settings.UNDO_WINDOW_MINUTES)):
            return None, f"Undo window ({settings.UNDO_WINDOW_MINUTES} minutes) has expired."

        # Mark as reversed
        tx.status = "reversed"
        tx.reversed_at = now

        # Update balances
        balance = await self.get_or_create_season_balance(farmer_uid)
        balance.total_spent = max(0.0, balance.total_spent - tx.amount)
        balance.money_left = balance.total_received - balance.total_spent
        balance.updated_at = now

        await self.session.flush()
        return tx, None
