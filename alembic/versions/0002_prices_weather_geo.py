"""Add auction_prices, weather_cache and pincode_locations tables."""

from alembic import op
import sqlalchemy as sa

revision = "0002_prices_weather_geo"
down_revision = "0001_ledger_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auction_prices",
        sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
        sa.Column("crop", sa.String(64), nullable=False),
        sa.Column("auction_date", sa.Date(), nullable=False),
        sa.Column("auctioneer", sa.String(255), nullable=False),
        sa.Column("lots", sa.Integer(), nullable=True),
        sa.Column("qty_arrived_kg", sa.Float(), nullable=True),
        sa.Column("qty_sold_kg", sa.Float(), nullable=True),
        sa.Column("max_price", sa.Float(), nullable=False),
        sa.Column("min_price", sa.Float(), nullable=False),
        sa.Column("avg_price", sa.Float(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("crop", "auction_date", "auctioneer",
                            name="uq_auction_crop_date_auctioneer"),
    )
    op.create_index("ix_auction_prices_crop_date", "auction_prices", ["crop", "auction_date"])

    op.create_table(
        "weather_cache",
        sa.Column("lat_grid", sa.Float(), primary_key=True),
        sa.Column("lng_grid", sa.Float(), primary_key=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data_json", sa.Text(), nullable=False),
    )

    op.create_table(
        "pincode_locations",
        sa.Column("pincode", sa.String(6), primary_key=True),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("place", sa.String(200), nullable=True),
        sa.Column("size_km", sa.Float(), nullable=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pincode_locations")
    op.drop_table("weather_cache")
    op.drop_index("ix_auction_prices_crop_date", table_name="auction_prices")
    op.drop_table("auction_prices")
