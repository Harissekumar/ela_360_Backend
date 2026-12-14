"""Create the current ledger schema before importing legacy records."""

from alembic import op
import sqlalchemy as sa

revision = "0001_ledger_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "farmer_season_balances",
        sa.Column("farmer_uid", sa.String(128), primary_key=True),
        sa.Column("total_spent", sa.Float(), nullable=False),
        sa.Column("total_received", sa.Float(), nullable=False),
        sa.Column("money_left", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "financial_transactions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("farmer_uid", sa.String(128), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("activity_date", sa.Date(), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("voice_note_url", sa.String(512)),
        sa.Column("bill_photo_url", sa.String(512)),
        sa.Column("bill_id", sa.String(128)),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reversed_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_financial_transactions_idempotency_key",
        "financial_transactions",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        "ix_financial_transactions_farmer_uid", "financial_transactions", ["farmer_uid"]
    )
    op.create_index("ix_financial_transactions_bill_id", "financial_transactions", ["bill_id"])
    op.create_index("idx_farmer_activity_date", "financial_transactions", ["farmer_uid", "activity_date"])
    op.create_index("idx_farmer_status", "financial_transactions", ["farmer_uid", "status"])
    op.create_table(
        "saved_bill_parts",
        sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
        sa.Column("farmer_uid", sa.String(128), nullable=False),
        sa.Column("bill_id", sa.String(128), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("farmer_uid", "bill_id", "category", name="uq_farmer_bill_category"),
    )


def downgrade() -> None:
    op.drop_table("saved_bill_parts")
    op.drop_table("financial_transactions")
    op.drop_table("farmer_season_balances")
