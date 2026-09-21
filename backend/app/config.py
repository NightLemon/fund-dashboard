import os

from pydantic_settings import BaseSettings

_default_db = "sqlite+aiosqlite:///./fund_dashboard.db"
# Azure App Service persists /home/data/ across restarts
if os.path.isdir("/home/data"):
    _default_db = "sqlite+aiosqlite:////home/data/fund_dashboard.db"


class Settings(BaseSettings):
    database_url: str = _default_db
    # SQLite development/tests may bootstrap themselves.  The Compose product
    # environment disables this and runs Alembic before any service starts.
    auto_create_schema: bool = True
    artifact_root: str = "./data/artifacts"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    crawler_eager: bool = True
    crawler_metrics_enabled: bool = True
    price_refresh_interval: int = 30
    snapshot_interval: int = 60
    nav_fetch_hours: list[int] = [18, 20, 22]
    holdings_check_day: int = 0  # Monday
    cors_origins: list[str] = ["http://localhost:5173"]
    log_level: str = "INFO"

    model_config = {"env_prefix": "FUND_"}


settings = Settings()
