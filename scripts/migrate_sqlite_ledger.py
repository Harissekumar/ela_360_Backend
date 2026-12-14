"""Import or reconcile a verified SQLite snapshot against the local PostgreSQL ledger."""

import argparse
from contextlib import closing
import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.config import settings
from app.db.models import FarmerSeasonBalance, FinancialTransaction, SavedBillPart

BATCH_SIZE = 500
TABLES = (FarmerSeasonBalance.__table__, FinancialTransaction.__table__, SavedBillPart.__table__)
LEGACY_OPTIONAL_COLUMNS = {"financial_transactions": {"bill_id", "bill_photo_url"}}


def sqlite_rows(source: sqlite3.Connection, table: sa.Table) -> sqlite3.Cursor | None:
    columns = {
        row["name"] for row in source.execute(f'PRAGMA table_info("{table.name}")')
    }
    if not columns and table is SavedBillPart.__table__:
        return None

    expected = set(table.columns.keys())
    allowed_missing = LEGACY_OPTIONAL_COLUMNS.get(table.name, set())
    if columns - expected or expected - columns - allowed_missing:
        raise ValueError(f"Unexpected legacy columns in {table.name}.")

    # The names come from checked-in SQLAlchemy metadata.
    projection = ", ".join(
        f'"{column.name}"' if column.name in columns else f'NULL AS "{column.name}"'
        for column in table.columns
    )
    return source.execute(f'SELECT {projection} FROM "{table.name}"')


def normalized_row(table: sa.Table, row: sqlite3.Row) -> dict[str, object]:
    values = dict(row)
    for column in table.columns:
        value = values[column.name]
        if value is None:
            continue
        if isinstance(column.type, sa.DateTime):
            timestamp = datetime.fromisoformat(value)
            # The legacy application wrote UTC even though SQLite omitted the offset.
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            values[column.name] = timestamp.astimezone(timezone.utc)
        elif isinstance(column.type, sa.Date):
            values[column.name] = date.fromisoformat(value)
    return values


async def reconcile_table(
    destination: AsyncConnection,
    source: sqlite3.Connection,
    table: sa.Table,
    *,
    verify_only: bool,
) -> int:
    cursor = sqlite_rows(source, table)
    primary_key = next(iter(table.primary_key.columns))
    expected_count = 0
    if cursor is not None:
        while rows := cursor.fetchmany(BATCH_SIZE):
            expected = [normalized_row(table, row) for row in rows]
            if not verify_only:
                await destination.execute(table.insert(), expected)
            keys = [row[primary_key.name] for row in expected]
            result = await destination.execute(
                sa.select(table).where(primary_key.in_(keys))
            )
            actual = {row[primary_key.name]: dict(row) for row in result.mappings()}
            if any(actual.get(row[primary_key.name]) != row for row in expected):
                raise ValueError(f"Row values differ in {table.name}.")
            expected_count += len(expected)

    actual_count = await destination.scalar(sa.select(sa.func.count()).select_from(table))
    if expected_count != actual_count:
        raise ValueError(f"Record counts differ in {table.name}.")
    return expected_count


async def transfer(
    source: sqlite3.Connection, *, verify_only: bool, dry_run: bool
) -> None:
    database = sa.make_url(settings.DATABASE_URL)
    expected_database = "ela360_test_db" if dry_run else "ela360_db"
    if (
        database.drivername != "postgresql+asyncpg"
        or database.host != "127.0.0.1"
        or database.database != expected_database
    ):
        raise ValueError(f"This operation requires the local {expected_database}.")
    engine = create_async_engine(database, hide_parameters=True)
    counts = {}
    try:
        async with engine.begin() as destination:
            names = ", ".join(table.name for table in TABLES)
            await destination.execute(sa.text(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE"))
            for table in TABLES:
                if not verify_only and await destination.scalar(
                    sa.select(sa.func.count()).select_from(table)
                ):
                    raise ValueError("Target contains records. Use --verify-only to reconcile.")
            for table in TABLES:
                counts[table.name] = await reconcile_table(
                    destination, source, table, verify_only=verify_only
                )
            if not verify_only:
                # A sequence restart is transactional and the table write lock prevents races.
                maximum = await destination.scalar(sa.select(sa.func.max(SavedBillPart.id)))
                next_id = max(1, (maximum or 0) + 1)
                await destination.execute(
                    sa.text(f"ALTER SEQUENCE saved_bill_parts_id_seq RESTART WITH {next_id}")
                )
            if dry_run:
                await destination.rollback()
                print("Rehearsal rolled back.")
    finally:
        await engine.dispose()

    for table_name, count in counts.items():
        print(f"{table_name}: {count} rows reconciled")


def open_source(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("BEGIN")
    return connection


def validate_source(source: sqlite3.Connection) -> None:
    if [tuple(row) for row in source.execute("PRAGMA integrity_check")] != [("ok",)]:
        raise ValueError("SQLite integrity check failed.")
    if source.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("SQLite contains invalid foreign keys.")
    tables = {
        row["name"]
        for row in source.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if tables - {table.name for table in TABLES}:
        raise ValueError("SQLite contains unrecognized application tables.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    with closing(open_source(args.snapshot)) as source:
        validate_source(source)
        asyncio.run(transfer(source, verify_only=args.verify_only, dry_run=args.dry_run))


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except (sa.exc.SQLAlchemyError, sqlite3.Error) as error:
        raise SystemExit(f"Database operation failed ({type(error).__name__}).") from None
