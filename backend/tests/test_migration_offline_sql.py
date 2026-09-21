"""Dialect SQL regression only; no real PostgreSQL server is exercised here."""

from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest

from app.config import settings


def _sql(monkeypatch, url, *, downgrade=False):
    monkeypatch.setattr(settings, "database_url", url)
    output = StringIO()
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"), output_buffer=output)
    if downgrade:
        command.downgrade(config, "20260921_0001:base", sql=True)
    else:
        command.upgrade(config, "head", sql=True)
    return " ".join(output.getvalue().split())


@pytest.mark.parametrize("name,column,target", [
    ("fk_run_observation", "observation_id", "crawler_observations"),
    ("fk_run_report", "quality_report_id", "crawler_quality_reports"),
])
def test_postgresql_offline_sql_creates_and_drops_run_foreign_keys(monkeypatch, name, column, target):
    url = "postgresql+asyncpg://unused:unused@offline.invalid/crawler"
    upgrade = _sql(monkeypatch, url)
    constraint = f"ALTER TABLE crawler_runs ADD CONSTRAINT {name} FOREIGN KEY({column}) REFERENCES {target} (id);"
    assert upgrade.count(constraint) == 1
    assert upgrade.index(f"CREATE TABLE {target} (") < upgrade.index(constraint)
    downgrade = _sql(monkeypatch, url, downgrade=True)
    drop = f"ALTER TABLE crawler_runs DROP CONSTRAINT {name};"
    assert downgrade.count(drop) == 1
    assert downgrade.index(drop) < downgrade.index(f"DROP TABLE {target};")


def test_sqlite_offline_sql_keeps_run_foreign_keys_inline(monkeypatch):
    upgrade = _sql(monkeypatch, "sqlite+aiosqlite:///:memory:")
    assert "CONSTRAINT fk_run_observation FOREIGN KEY(observation_id) REFERENCES crawler_observations (id)" in upgrade
    assert "CONSTRAINT fk_run_report FOREIGN KEY(quality_report_id) REFERENCES crawler_quality_reports (id)" in upgrade
    assert "ALTER TABLE crawler_runs ADD CONSTRAINT" not in upgrade
