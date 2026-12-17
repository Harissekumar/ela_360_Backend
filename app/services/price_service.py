"""Fetches and stores cardamom auction prices from the Spices Board public page."""
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.price_models import AuctionPrice

logger = logging.getLogger(__name__)

SPICES_BOARD_DAILY_PRICE_URL = (
    "https://www.indianspices.com/marketing/price/domestic/daily-price-small.html"
)
_USER_AGENT = "Ela360/1.0 (cardamom farmer app; +https://ela360.app)"
_CROP = "small_cardamom"
_MAX_PRICE_RS = 20_000.0
_FETCH_DAYS = 30


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class ParsedAuction:
    auction_date: date
    auctioneer: str
    lots: Optional[int]
    qty_arrived_kg: Optional[float]
    qty_sold_kg: Optional[float]
    max_price: float
    min_price: float
    avg_price: float


@dataclass
class ParseResult:
    table_found: bool
    auctions: list = field(default_factory=list)
    rejected: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# HTML parsing
# ---------------------------------------------------------------------------

class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._depth = 0
        self.in_row = False
        self.in_cell = False
        self.rows: list[list[str]] = []
        self._current_row: list[str] = []
        self._current_cell: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
        elif tag == "tr" and self._depth > 0:
            self.in_row = True
            self._current_row = []
        elif tag in ("td", "th") and self.in_row:
            self.in_cell = True
            self._current_cell = []

    def handle_endtag(self, tag):
        if tag == "table":
            self._depth = max(0, self._depth - 1)
        elif tag == "tr" and self.in_row:
            self.in_row = False
            if self._current_row:
                self.rows.append(self._current_row)
        elif tag in ("td", "th") and self.in_cell:
            self.in_cell = False
            self._current_row.append(" ".join(self._current_cell).strip())

    def handle_data(self, data):
        if self.in_cell:
            self._current_cell.append(data)

    def handle_entityref(self, name):
        if self.in_cell and name == "nbsp":
            self._current_cell.append(" ")


def _normalise_header(h: str) -> str:
    return h.lower().replace(".", "").replace("(", "").replace(")", "").replace("/", "").strip()


_HEADER_MAP = {
    "date of auction": "date",
    "date": "date",
    "auctioneer": "auctioneer",
    "no of lots": "lots",
    "noof lots": "lots",
    "lots": "lots",
    "total qty arrived kgs": "arrived",
    "qty arrived kgs": "arrived",
    "qty arrived kg": "arrived",
    "total qty arrived": "arrived",
    "qty sold kgs": "sold",
    "qty sold kg": "sold",
    "qty sold": "sold",
    "maxprice": "max",
    "max price": "max",
    "maxprice rskg": "max",
    "maximum price": "max",
    "minprice": "min",
    "min price": "min",
    "minprice rskg": "min",
    "minimum price": "min",
    "avgprice": "avg",
    "avgprice rskg": "avg",
    "avgprice rskgavgprice": "avg",
    "avg price rskg": "avg",
    "avg price": "avg",
    "average price": "avg",
}


def parse_auction_table(html: str, today: Optional[date] = None) -> ParseResult:
    """Parse the Spices Board HTML and return a ParseResult."""
    if today is None:
        today = date.today()
    ten_years_ago = date(today.year - 10, today.month, today.day)

    parser = _TableParser()
    parser.feed(html)

    if not parser.rows:
        logger.warning("price_service: no table rows found in HTML")
        return ParseResult(table_found=False)

    header_row_idx = None
    col_map: dict[int, str] = {}
    for i, row in enumerate(parser.rows):
        mapping = {}
        for j, cell in enumerate(row):
            key = _HEADER_MAP.get(_normalise_header(cell))
            if key:
                mapping[j] = key
        if "date" in mapping.values() and "avg" in mapping.values():
            header_row_idx = i
            col_map = mapping
            break

    if header_row_idx is None:
        logger.warning("price_service: could not find header row in table")
        return ParseResult(table_found=False)

    auctions: list[ParsedAuction] = []
    rejected: list[str] = []

    for row in parser.rows[header_row_idx + 1:]:
        d: dict[str, str] = {}
        for j, field_name in col_map.items():
            if j < len(row):
                d[field_name] = row[j].strip()

        if not d.get("date") or not d.get("avg"):
            continue

        try:
            auction_date = datetime.strptime(d["date"], "%d-%b-%Y").date()
        except ValueError:
            try:
                auction_date = datetime.strptime(d["date"], "%d/%m/%Y").date()
            except ValueError:
                logger.debug("price_service: unparseable date %r", d["date"])
                continue

        if auction_date > today:
            rejected.append(f"future date: {auction_date}")
            continue
        if auction_date < ten_years_ago:
            rejected.append(f"date too old: {auction_date}")
            continue

        def _float(key: str) -> Optional[float]:
            raw = d.get(key, "").replace(",", "").strip()
            try:
                return float(raw) if raw else None
            except ValueError:
                return None

        def _int(key: str) -> Optional[int]:
            raw = d.get(key, "").replace(",", "").strip()
            try:
                return int(float(raw)) if raw else None
            except ValueError:
                return None

        avg = _float("avg")
        max_ = _float("max")
        min_ = _float("min")

        if avg is None or max_ is None or min_ is None:
            continue
        if not (0 < min_ <= avg <= max_):
            rejected.append(
                f"prices out of order: min={min_} avg={avg} max={max_} ({d.get('auctioneer', '?')})"
            )
            continue
        if max_ > _MAX_PRICE_RS:
            logger.debug("price_service: max price %s above ceiling, skipping", max_)
            continue

        arrived = _float("arrived")
        sold = _float("sold")
        if arrived is not None and sold is not None and sold > arrived:
            sold = arrived

        auctioneer = d.get("auctioneer", "").strip() or "Unknown"
        auctions.append(ParsedAuction(
            auction_date=auction_date,
            auctioneer=auctioneer,
            lots=_int("lots"),
            qty_arrived_kg=arrived,
            qty_sold_kg=sold,
            max_price=max_,
            min_price=min_,
            avg_price=avg,
        ))

    return ParseResult(table_found=True, auctions=auctions, rejected=rejected)


# ---------------------------------------------------------------------------
# Network fetch
# ---------------------------------------------------------------------------

async def fetch_page(url: str = SPICES_BOARD_DAILY_PRICE_URL) -> str:
    """Fetch the Spices Board price page and return its HTML."""
    from_date = date.today().replace(day=1)  # rough start; server filters
    today = date.today()
    form_data = {
        "aname": "",
        "searchfdate": from_date.strftime("%d-%m-%Y"),
        "searchtdate": today.strftime("%d-%m-%Y"),
        "button": "Search",
    }
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        resp = await client.post(
            url,
            data=form_data,
            headers={
                "User-Agent": _USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        resp.raise_for_status()
        return resp.text


# ---------------------------------------------------------------------------
# Save + combined fetch-and-store
# ---------------------------------------------------------------------------

async def save_auctions(session: AsyncSession, auctions: list[ParsedAuction]) -> int:
    """Insert new auction rows; skip duplicates. Returns count inserted. Does not commit."""
    inserted = 0
    for a in auctions:
        try:
            exists = await session.scalar(
                select(AuctionPrice.id).where(
                    AuctionPrice.crop == _CROP,
                    AuctionPrice.auction_date == a.auction_date,
                    AuctionPrice.auctioneer == a.auctioneer,
                )
            )
            if exists is not None:
                continue
            session.add(AuctionPrice(
                crop=_CROP,
                fetched_at=datetime.now(timezone.utc),
                auction_date=a.auction_date,
                auctioneer=a.auctioneer,
                lots=a.lots,
                qty_arrived_kg=a.qty_arrived_kg,
                qty_sold_kg=a.qty_sold_kg,
                max_price=a.max_price,
                min_price=a.min_price,
                avg_price=a.avg_price,
            ))
            inserted += 1
        except Exception as exc:
            logger.warning("price_service: insert failed: %s", exc)
    if inserted:
        logger.info("price_service: inserted %d new rows", inserted)
    return inserted


async def fetch_and_store(session: AsyncSession) -> tuple[int, bool]:
    """Fetch the Spices Board page, parse it, save new rows. Returns (inserted, table_found)."""
    try:
        html = await fetch_page()
    except Exception as exc:
        logger.error("price_service: fetch failed: %s", exc)
        raise

    result = parse_auction_table(html)
    if not result.table_found or not result.auctions:
        logger.warning("price_service: no valid rows parsed (table_found=%s)", result.table_found)
        return 0, result.table_found

    n = await save_auctions(session, result.auctions)
    if n > 0:
        await session.commit()
    return n, result.table_found


# ---------------------------------------------------------------------------
# Query helpers — summaries the Flutter app reads
# ---------------------------------------------------------------------------

async def get_latest(session: AsyncSession) -> Optional[dict]:
    """Return the latest auction day summary, or None if the table is empty."""
    result = await session.execute(
        select(AuctionPrice)
        .where(AuctionPrice.crop == _CROP)
        .order_by(AuctionPrice.auction_date.desc())
        .limit(50)
    )
    rows = result.scalars().all()
    if not rows:
        return None

    latest_date = rows[0].auction_date
    latest_rows = [r for r in rows if r.auction_date == latest_date]

    prev_rows = [r for r in rows if r.auction_date < latest_date]
    prev_date = prev_rows[0].auction_date if prev_rows else None
    prev_day_rows = [r for r in prev_rows if r.auction_date == prev_date] if prev_date else []

    return {
        "crop": _CROP,
        "day": _day_summary(latest_date, latest_rows),
        "auctions": [_auction_dict(r) for r in latest_rows],
        "previousDay": _day_summary(prev_date, prev_day_rows) if prev_day_rows else None,
        "changeFromPrevious": _change(latest_rows, prev_day_rows),
        "source": "Spices Board e-auction",
    }


async def get_history(session: AsyncSession, days: int) -> dict:
    """Return daily summaries + raw auctions for the past `days` days."""
    result = await session.execute(
        select(AuctionPrice)
        .where(AuctionPrice.crop == _CROP)
        .order_by(AuctionPrice.auction_date.desc())
        .limit(days * 4)
    )
    rows = result.scalars().all()

    by_date: dict[date, list[AuctionPrice]] = {}
    for r in rows:
        by_date.setdefault(r.auction_date, []).append(r)

    dates_sorted = sorted(by_date.keys())
    if len(dates_sorted) > days:
        dates_sorted = dates_sorted[-days:]

    points = [_day_summary(d, by_date[d]) for d in dates_sorted]
    auctions = [_auction_dict(r) for d in reversed(dates_sorted) for r in by_date[d]]

    return {"crop": _CROP, "days": days, "points": points, "auctions": auctions}


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _weighted_avg(rows: list[AuctionPrice]) -> float:
    total_kg = sum(r.qty_sold_kg or 0 for r in rows)
    if total_kg > 0:
        return sum((r.qty_sold_kg or 0) * r.avg_price for r in rows) / total_kg
    return sum(r.avg_price for r in rows) / len(rows)


def _day_summary(auction_date, rows: list[AuctionPrice]) -> dict:
    return {
        "date": auction_date.isoformat(),
        "avgPrice": round(_weighted_avg(rows), 2),
        "maxPrice": max(r.max_price for r in rows),
        "minPrice": min(r.min_price for r in rows),
        "qtySoldKg": sum(r.qty_sold_kg for r in rows if r.qty_sold_kg is not None) or None,
        "auctionCount": len(rows),
    }


def _auction_dict(r: AuctionPrice) -> dict:
    return {
        "date": r.auction_date.isoformat(),
        "auctioneer": r.auctioneer,
        "lots": r.lots,
        "qtyArrivedKg": r.qty_arrived_kg,
        "qtySoldKg": r.qty_sold_kg,
        "maxPrice": r.max_price,
        "minPrice": r.min_price,
        "avgPrice": r.avg_price,
    }


def _change(latest: list[AuctionPrice], prev: list[AuctionPrice]) -> Optional[float]:
    if not prev:
        return None
    return round(_weighted_avg(latest) - _weighted_avg(prev), 2)
