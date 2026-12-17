"""Prices feature: reading the Spices Board auction table, saving, and the API.

The fixture copies the real table's headers and two real rows from
11 Dec 2026, plus rows the reader must reject.
"""
from datetime import date
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.db.price_models import AuctionPrice
from app.db.session import Base, async_session_factory, engine
from app.main import app
from app.services import price_service as ps

TODAY = date(2026, 12, 12)

PAGE = """
<html><body>
<h2>Daily Auction Price of Small Cardamom</h2>
<form><table><tr><td>Auctioneer like</td><td><input></td></tr></table></form>
<table class="table">
 <thead><tr>
  <th>Sno</th><th>Date of Auction</th><th>Auctioneer</th><th>No.of Lots</th>
  <th>Total Qty Arrived (Kgs)</th><th>Qty Sold (Kgs)</th>
  <th>MaxPrice (Rs./Kg)</th><th>MinPrice (Rs./Kg)</th><th>Avg.Price (Rs./Kg)</th>
 </tr></thead>
 <tbody>
  <tr><td>1</td><td>11-Dec-2026</td><td>South Indian Green Cardamom Company Ltd, Kochi</td>
      <td>181</td><td>48537.1</td><td>46883</td><td>3313.00</td><td>2408.00</td><td>2631.39</td></tr>
  <tr><td>2</td><td>11-Dec-2026</td><td>Cardamom Planters&#39; Association, Santhanpara</td>
      <td>111</td><td>21979.9</td><td>21006.5</td><td>2940.00</td><td>2333.00</td><td>2554.88</td></tr>
  <tr><td>3</td><td>10-Dec-2026</td><td>Mas Enterprises, Vandanmettu</td>
      <td>204</td><td>60,495.9</td><td>60,495.9</td><td>3,519.00</td><td>2,475.00</td><td>2,708.88</td></tr>
  <tr><td>4</td><td>10-Dec-2026</td><td>Broken Row Traders</td>
      <td>10</td><td>100</td><td>90</td><td>2000.00</td><td>2500.00</td><td>2200.00</td></tr>
  <tr><td>5</td><td>31-Dec-2027</td><td>Future Auction Co</td>
      <td>10</td><td>100</td><td>90</td><td>3000.00</td><td>2000.00</td><td>2500.00</td></tr>
  <tr><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
 </tbody>
</table>
</body></html>
"""


def test_reads_every_good_row_and_rejects_bad_ones():
    r = ps.parse_auction_table(PAGE, today=TODAY)
    assert r.table_found
    assert [a.auctioneer for a in r.auctions] == [
        "South Indian Green Cardamom Company Ltd, Kochi",
        "Cardamom Planters' Association, Santhanpara",
        "Mas Enterprises, Vandanmettu",
    ]
    first = r.auctions[0]
    assert first.auction_date == date(2026, 12, 11)
    assert (first.lots, first.qty_arrived_kg, first.qty_sold_kg) == (181, 48537.1, 46883)
    assert (first.max_price, first.min_price, first.avg_price) == (3313.0, 2408.0, 2631.39)
    # Commas in numbers are read correctly.
    assert r.auctions[2].qty_sold_kg == 60495.9 and r.auctions[2].max_price == 3519.0
    assert len(r.rejected) == 2
    assert "out of order" in r.rejected[0]
    assert "future" in r.rejected[1]


def test_page_without_the_table_is_reported():
    r = ps.parse_auction_table("<html><table><tr><td>Hello</td></tr></table></html>",
                               today=TODAY)
    assert not r.table_found and r.auctions == []


FIXTURES = Path(__file__).parent / "fixtures"


def test_reads_the_real_archive_page():
    """daily-price-small.html as fetched on 12 Dec 2026 (10 newest auctions)."""
    html = (FIXTURES / "spices_board_daily_price_small_2026-12-12.html").read_text("utf-8")
    r = ps.parse_auction_table(html, today=TODAY)
    assert r.table_found and r.rejected == []
    assert len(r.auctions) == 10
    first, last = r.auctions[0], r.auctions[-1]
    assert first.auction_date == date(2026, 12, 12)
    assert first.auctioneer.endswith("Thekkady")
    assert (first.lots, first.qty_sold_kg, first.avg_price) == (286, 98645.1, 2625.66)
    assert last.auction_date == date(2026, 12, 7)
    assert last.auctioneer == "SUGANDHAGIRI SPICES PROMOTERS&TRADERS Pvt Ltd"


def test_daily_price_page_has_only_the_newest_auction():
    """daily-price.html shows one small-cardamom row plus a large-cardamom
    table; the reader takes the one row and ignores large cardamom. This is
    why the service reads daily-price-small.html instead."""
    html = (FIXTURES / "spices_board_daily_price_2026-12-12.html").read_text("utf-8")
    r = ps.parse_auction_table(html, today=TODAY)
    assert r.table_found and r.rejected == []
    assert [a.auction_date for a in r.auctions] == [date(2026, 12, 12)]


def test_service_reads_the_archive_page():
    assert ps.SPICES_BOARD_DAILY_PRICE_URL.endswith("/daily-price-small.html")


@pytest_asyncio.fixture
async def clean_prices():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_session_factory() as s:
        await s.execute(delete(AuctionPrice))
        await s.commit()
    yield
    async with async_session_factory() as s:
        await s.execute(delete(AuctionPrice))
        await s.commit()


async def _load(html=PAGE):
    parsed = ps.parse_auction_table(html, today=TODAY)
    async with async_session_factory() as s:
        n = await ps.save_auctions(s, parsed.auctions)
        await s.commit()
    return n


async def test_saving_twice_never_duplicates(clean_prices):
    assert await _load() == 3
    assert await _load() == 0


async def test_latest_day_combines_its_auctions(clean_prices):
    await _load()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/v1/prices/cardamom/latest")
    assert res.status_code == 200, res.text
    data = res.json()
    day = data["day"]
    assert day["date"] == "2026-12-11" and day["auctionCount"] == 2
    # Weighted by kg sold: (2631.39*46883 + 2554.88*21006.5) / 67889.5
    expected = round((2631.39 * 46883 + 2554.88 * 21006.5) / (46883 + 21006.5), 2)
    assert day["avgPrice"] == expected
    assert day["maxPrice"] == 3313.0 and day["minPrice"] == 2333.0
    assert day["qtySoldKg"] == 67889.5
    assert data["previousDay"]["date"] == "2026-12-10"
    assert data["changeFromPrevious"] == round(expected - 2708.88, 2)
    assert len(data["auctions"]) == 2
    assert data["source"] == "Spices Board e-auction"


async def test_history_gives_one_point_per_day_oldest_first(clean_prices):
    await _load()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/v1/prices/cardamom/history?days=30")
    data = res.json()
    assert [p["date"] for p in data["points"]] == ["2026-12-10", "2026-12-11"]
    assert len(data["auctions"]) == 3

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        three_years = await client.get("/api/v1/prices/cardamom/history?days=1095")
        too_long = await client.get("/api/v1/prices/cardamom/history?days=1200")
    assert three_years.status_code == 200
    assert too_long.status_code == 422


async def test_no_prices_yet_is_a_clear_404(clean_prices):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/v1/prices/cardamom/latest")
    assert res.status_code == 404
    assert res.json()["detail"]["code"] == "no_prices_yet"


async def test_refresh_uses_the_page_and_reports_counts(clean_prices, monkeypatch):
    async def fake_fetch(url=ps.SPICES_BOARD_DAILY_PRICE_URL):
        return PAGE
    monkeypatch.setattr(ps, "fetch_page", fake_fetch)
    monkeypatch.setattr(ps, "parse_auction_table",
                        lambda html, today=None, _orig=ps.parse_auction_table: _orig(html, TODAY))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/api/v1/prices/cardamom/refresh")
    assert res.status_code == 200, res.text
    assert res.json()["new"] == 3 and res.json()["tableFound"] is True
