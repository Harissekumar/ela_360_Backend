"""Reads the Spices Board small-cardamom auction prices once and saves new
auctions. For the scheduled job in production, and for a quick local check:

    cd backend
    venv\Scripts\python.exe -X utf8 scripts\fetch_prices.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import price_models  # noqa: E402,F401
from app.db.session import Base, async_session_factory, engine  # noqa: E402
from app.services.price_service import latest_summary, refresh_prices  # noqa: E402


async def main():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_session_factory() as session:
        r = await refresh_prices(session)
        await session.commit()
        print(f"Table found: {r.table_found} | rows read: {r.read} | new: {r.new}")
        for why in r.rejected:
            print("  skipped:", why)
        s = await latest_summary(session)
        if s:
            d = s["day"]
            print(f"Latest day {d['date']}: avg Rs {d['avgPrice']}/kg, max {d['maxPrice']}, "
                  f"min {d['minPrice']}, {d['auctionCount']} auction(s), "
                  f"change {s['changeFromPrevious']}")
            for a in s["auctions"]:
                print(f"  {a['auctioneer']}: avg {a['avgPrice']}, sold {a['qtySoldKg']} kg")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
