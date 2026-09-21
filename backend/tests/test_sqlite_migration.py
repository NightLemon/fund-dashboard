import asyncio
import hashlib
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config import settings


SCRIPT = Path(__file__).parents[1] / "scripts" / "migrate_sqlite.py"
SPEC = importlib.util.spec_from_file_location("sqlite_migration_tool", SCRIPT)
assert SPEC and SPEC.loader
migration = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = migration
SPEC.loader.exec_module(migration)


def _legacy_source(path: Path) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE funds (code TEXT PRIMARY KEY, name TEXT NOT NULL, fund_type TEXT,
            tracking_index_secid TEXT, tracking_index_name TEXT, added_at TEXT, is_active INTEGER);
        CREATE TABLE fund_holdings (id INTEGER PRIMARY KEY, fund_code TEXT, quarter TEXT,
            stock_code TEXT, stock_name TEXT, weight_pct REAL, shares_held REAL,
            market_value REAL, fetched_at TEXT);
        CREATE TABLE fund_nav_history (id INTEGER PRIMARY KEY, fund_code TEXT, nav_date TEXT,
            unit_nav REAL, cumulative_nav REAL, daily_change_pct REAL, fetched_at TEXT);
        CREATE TABLE estimation_snapshots (id INTEGER PRIMARY KEY, fund_code TEXT, snapshot_time TEXT,
            estimated_nav REAL, estimated_change_pct REAL, base_nav REAL);
        CREATE TABLE user_positions (id INTEGER PRIMARY KEY, fund_code TEXT, shares REAL,
            avg_cost REAL, created_at TEXT, updated_at TEXT);
        """
    )
    connection.execute(
        "INSERT INTO funds VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("110011", "易方达", "混合型", None, None, "2026-09-20T10:00:00", 1),
    )
    connection.execute(
        "INSERT INTO fund_holdings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (1, "110011", "2026Q2", "600000", "浦发银行", 3.2, 10.0, 100.0, "2026-09-20T10:00:00"),
    )
    connection.execute(
        "INSERT INTO fund_nav_history VALUES (?, ?, ?, ?, ?, ?, ?)",
        (1, "110011", "2026-09-20", 1.1, 1.2, 0.5, "2026-09-20T10:00:00"),
    )
    connection.execute(
        "INSERT INTO estimation_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        (1, "110011", "2026-09-20T10:00:00", 1.11, 1.0, 1.1),
    )
    connection.execute(
        "INSERT INTO user_positions VALUES (?, ?, ?, ?, ?, ?)",
        (1, "110011", 100.0, 1.0, "2026-09-20T10:00:00", "2026-09-20T10:00:00"),
    )
    connection.commit()
    connection.close()


def _upgrade_target(target_url: str, monkeypatch) -> None:
    monkeypatch.setattr(settings, "database_url", target_url)
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    command.upgrade(config, "head")


def _rows(path: Path, table: str) -> int:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    finally:
        connection.close()


def test_readonly_dry_run_apply_and_idempotency(tmp_path, monkeypatch):
    source = tmp_path / "legacy.sqlite3"
    target = tmp_path / "target.sqlite3"
    _legacy_source(source)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    target_url = f"sqlite+aiosqlite:///{target.as_posix()}"
    _upgrade_target(target_url, monkeypatch)

    dry_run = asyncio.run(migration.migrate(str(source), target_url))
    assert dry_run["mode"] == "dry-run"
    assert all(item["read"] == 1 and item["written"] == 0 for item in dry_run["tables"].values())
    assert all(item["would_write"] == 1 for item in dry_run["tables"].values())
    assert source_hash == hashlib.sha256(source.read_bytes()).hexdigest()
    assert all(_rows(target, table) == 0 for table in migration.BUSINESS_TABLES)

    applied = asyncio.run(migration.migrate(str(source), target_url, apply=True))
    assert all(item["written"] == 1 and item["skipped"] == 0 for item in applied["tables"].values())
    assert all(_rows(target, table) == 1 for table in migration.BUSINESS_TABLES)
    assert applied["manifest_sha256"] == dry_run["manifest_sha256"]

    repeated = asyncio.run(migration.migrate(str(source), target_url, apply=True))
    assert all(item["written"] == 0 and item["skipped"] == 1 for item in repeated["tables"].values())
    assert repeated["manifest_sha256"] == applied["manifest_sha256"]


def test_rejects_source_as_sqlite_target(tmp_path):
    source = tmp_path / "legacy.sqlite3"
    _legacy_source(source)
    with pytest.raises(migration.MigrationError, match="different databases"):
        asyncio.run(migration.migrate(str(source), f"sqlite+aiosqlite:///{source.as_posix()}"))
