"""Copy legacy business tables from a SQLite file into the Alembic-managed DB.

The source connection always uses SQLite URI ``mode=ro``.  A run is a dry run
unless ``--apply`` is passed; ``--dry-run`` is retained as an explicit spelling
for automation.  Crawler ingestion tables intentionally are not legacy input.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import Boolean, DateTime, MetaData, Table, and_, inspect, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

# Import both model modules so Base.metadata represents the destination schema.
from app.database import Base
from app.models import crawler as _crawler_models  # noqa: F401
from app.models import fund as _fund_models  # noqa: F401


BUSINESS_TABLES: dict[str, tuple[str, ...]] = {
    "funds": ("code",),
    "fund_holdings": ("fund_code", "quarter", "stock_code"),
    "fund_nav_history": ("fund_code", "nav_date"),
    "estimation_snapshots": ("fund_code", "snapshot_time"),
    "user_positions": ("fund_code",),
}


class MigrationError(ValueError):
    """An invalid or unsafe migration invocation."""


def _readonly_source(path_value: str) -> tuple[sqlite3.Connection, Path]:
    path = Path(path_value).expanduser().resolve(strict=True)
    if not path.is_file():
        raise MigrationError("source must be an existing SQLite file")
    # ``uri=True`` plus mode=ro prevents accidental source creation or writes.
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection, path


def _redacted_url(value: str | URL) -> str:
    return make_url(value).render_as_string(hide_password=True)


def _sqlite_target_path(target_url: str) -> Path | None:
    url = make_url(target_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    return Path(url.database).expanduser().resolve()


def _validate_distinct_destination(source_path: Path, target_url: str) -> None:
    try:
        target_path = _sqlite_target_path(target_url)
    except Exception as exc:
        raise MigrationError("target-url is not a valid database URL") from exc
    if target_path is not None and target_path == source_path:
        raise MigrationError("source and target must be different databases")


def _async_target_url(target_url: str) -> str:
    """Accept ordinary SQLite/PostgreSQL URLs while using the installed async drivers."""
    url = make_url(target_url)
    backend = url.get_backend_name()
    if backend == "sqlite":
        return str(url.set(drivername="sqlite+aiosqlite"))
    if backend == "postgresql":
        return str(url.set(drivername="postgresql+asyncpg"))
    raise MigrationError("target database must be SQLite or PostgreSQL")


def _source_rows(connection: sqlite3.Connection, table_name: str) -> list[dict[str, Any]]:
    existing = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if table_name not in existing:
        return []
    # Table names are fixed constants, never user-provided identifiers.
    return [dict(row) for row in connection.execute(f'SELECT * FROM "{table_name}"')]


def _coerce(value: Any, column) -> Any:
    if value is None:
        return None
    if isinstance(column.type, DateTime) and isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(column.type, Boolean):
        return bool(value)
    return value


def _canonical(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return {"bytes_sha256": hashlib.sha256(value).hexdigest()}
    return value


def _manifest(rows_by_table: dict[str, list[dict[str, Any]]]) -> str:
    payload: list[dict[str, Any]] = []
    for name, natural_key in BUSINESS_TABLES.items():
        rows = rows_by_table[name]
        canonical_rows = [
            {column: _canonical(value) for column, value in sorted(row.items())}
            for row in rows
        ]
        canonical_rows.sort(key=lambda row: tuple(str(row.get(key, "")) for key in natural_key))
        payload.append({"table": name, "rows": canonical_rows})
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _comparable(values: dict[str, Any]) -> dict[str, Any]:
    return {name: _canonical(value) for name, value in values.items()}


def _upsert_statement(table: Table, values: dict[str, Any], natural_key: tuple[str, ...], dialect: str):
    update_values = {name: value for name, value in values.items() if name not in natural_key}
    if dialect == "sqlite":
        return sqlite_insert(table).values(values).on_conflict_do_update(
            index_elements=list(natural_key), set_=update_values
        )
    if dialect == "postgresql":
        return postgresql_insert(table).values(values).on_conflict_do_update(
            index_elements=list(natural_key), set_=update_values
        )
    raise MigrationError("target database must be SQLite or PostgreSQL")


async def _target_table_names(connection: AsyncConnection) -> set[str]:
    return set(await connection.run_sync(lambda sync_connection: inspect(sync_connection).get_table_names()))


async def migrate(source: str, target_url: str, *, apply: bool = False) -> dict[str, Any]:
    """Run one deterministic legacy migration and return report-friendly data."""
    source_connection, source_path = _readonly_source(source)
    try:
        _validate_distinct_destination(source_path, target_url)
        rows_by_table = {name: _source_rows(source_connection, name) for name in BUSINESS_TABLES}
    finally:
        source_connection.close()

    async_target_url = _async_target_url(target_url)
    engine = create_async_engine(async_target_url)
    counts = {
        name: {"read": len(rows), "written": 0, "skipped": 0, "would_write": 0}
        for name, rows in rows_by_table.items()
    }
    try:
        async with engine.begin() as connection:
            available = await _target_table_names(connection)
            required = set(BUSINESS_TABLES)
            missing = sorted(required - available)
            if missing:
                raise MigrationError("target schema is missing required business tables; run alembic upgrade first")

            for table_name, natural_key in BUSINESS_TABLES.items():
                table = Base.metadata.tables[table_name]
                source_columns = set(rows_by_table[table_name][0]) if rows_by_table[table_name] else set()
                if rows_by_table[table_name] and not set(natural_key).issubset(source_columns):
                    raise MigrationError(f"source table {table_name} lacks its natural key")
                allowed = {column.name for column in table.columns if column.name != "id"}
                for raw_row in rows_by_table[table_name]:
                    values = {
                        name: _coerce(value, table.c[name])
                        for name, value in raw_row.items()
                        if name in allowed
                    }
                    if not set(natural_key).issubset(values):
                        raise MigrationError(f"source table {table_name} lacks its natural key")
                    predicate = and_(*(table.c[name] == values[name] for name in natural_key))
                    current = (await connection.execute(select(table).where(predicate))).mappings().first()
                    if current is not None:
                        expected = _comparable(values)
                        actual = _comparable({name: current[name] for name in values})
                        if actual == expected:
                            counts[table_name]["skipped"] += 1
                            continue
                    if apply:
                        await connection.execute(_upsert_statement(table, values, natural_key, connection.dialect.name))
                        counts[table_name]["written"] += 1
                    else:
                        counts[table_name]["would_write"] += 1
    finally:
        await engine.dispose()

    return {
        "mode": "apply" if apply else "dry-run",
        "tables": counts,
        "manifest_sha256": _manifest(rows_by_table),
        "target": _redacted_url(async_target_url),
    }


def _arguments(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only SQLite legacy migration")
    parser.add_argument("--source", required=True, help="path to the legacy SQLite database")
    parser.add_argument("--target-url", required=True, help="destination SQLAlchemy async URL")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report changes without writing (default)")
    mode.add_argument("--apply", action="store_true", help="write idempotent upserts to the destination")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        report = asyncio.run(migrate(args.source, args.target_url, apply=args.apply))
    except (MigrationError, OSError, sqlite3.Error, ValueError) as exc:
        # Do not echo database URLs: command lines may contain credentials.
        print(f"migration failed: {type(exc).__name__}: {str(exc)}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
