r"""Fills in past auctions from the Spices Board archive, page by page.

The archive page (daily-price-small.html) shows 10 auctions per page,
newest first; ?page=2, ?page=3 ... go back to 2014. About 60 pages cover a
year, about 180 pages three years. Run once on a new database so the 30D / 90D / 1Y charts have data:

    cd backend
    venv\Scripts\python.exe -X utf8 scripts\backfill_prices.py
    venv\Scripts\python.exe -X utf8 scripts\backfill_prices.py --days 366

Safe to run again: auctions already saved are skipped. Waits a little
between pages so the Spices Board site isn't hammered.
"""
import argparse
import asyncio
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import price_models  # noqa: E402,F401
from app.db.session import Base, async_session_factory, engine  # noqa: E402
from app.services.price_service import (  # noqa: E402
    SPICES_BOARD_DAILY_PRICE_URL, fetch_page, parse_auction_table, save_auctions)


async def main(days: int, delay: float, max_pages: int):
    cutoff = date.today() - timedelta(days=days)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    total_new = total_read = 0
    for page in range(1, max_pages + 1):
        url = SPICES_BOARD_DAILY_PRICE_URL + (f"?page={page}" if page > 1 else "")
        try:
            html = await fetch_page(url)
        except Exception as e:
            print(f"Page {page}: could not read ({e}). Stopping; run again later.")
            break
        parsed = parse_auction_table(html)
        if not parsed.table_found:
            print(f"Page {page}: price table not found. Stopping.")
            break
        wanted = [a for a in parsed.auctions if a.auction_date >= cutoff]
        async with async_session_factory() as session:
            new = await save_auctions(session, wanted, source_url=url)
            await session.commit()
        total_new += new
        total_read += len(wanted)
        oldest = min((a.auction_date for a in parsed.auctions), default=None)
        print(f"Page {page}: {len(parsed.auctions)} auctions, {new} new, "
              f"oldest {oldest}, skipped {len(parsed.rejected)}")
        if oldest is None or oldest < cutoff:
            break
        await asyncio.sleep(delay)
    print(f"Done: {total_read} auctions since {cutoff}, {total_new} newly saved.")
    await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--days", type=int, default=1096, help="how far back (default 3 years)")
    p.add_argument("--delay", type=float, default=1.5, help="seconds between pages")
    p.add_argument("--max-pages", type=int, default=250)
    a = p.parse_args()
    asyncio.run(main(a.days, a.delay, a.max_pages))
