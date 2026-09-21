"""Alembic environment for the application's async SQLAlchemy URLs."""

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config import settings
from app.database import Base
from app.models import crawler as _crawler_models  # noqa: F401 - register metadata
from app.models import fund as _fund_models  # noqa: F401 - register metadata

config = context.config
database_url = settings.database_url
config.set_main_option("sqlalchemy.url", database_url)
target_metadata = Base.metadata


def _offline_url(url: str) -> str:
    """Alembic SQL output needs a synchronous dialect name, not an async driver."""
    parsed = make_url(url)
    if parsed.drivername == "sqlite+aiosqlite":
        return str(parsed.set(drivername="sqlite"))
    if parsed.drivername == "postgresql+asyncpg":
        return str(parsed.set(drivername="postgresql"))
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_offline_url(database_url),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = database_url
    connectable = async_engine_from_config(configuration, prefix="sqlalchemy.", poolclass=pool.NullPool)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(_run_migrations_online())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
