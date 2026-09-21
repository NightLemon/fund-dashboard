"""Small local JSON API for read-only operational inspection.

It is deliberately independent of MCP, so an optional MCP installation cannot
turn absence of that package into a failure of local evidence tooling.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawler.repair import redact
from app.models import crawler as m


class ReadOnlyCrawlerTools:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], manifest_root: str | Path):
        self.sessions = sessions
        self.manifest_root = Path(manifest_root).resolve()

    async def list_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self.sessions() as session:
            rows = await session.scalars(
                select(m.CrawlRun).order_by(m.CrawlRun.started_at.desc()).limit(min(max(limit, 1), 1000))
            )
            return [redact({"id": row.id, "source_id": row.source_id, "status": row.status,
                            "attempts": row.attempts, "observation_id": row.observation_id,
                            "artifact_hash": row.artifact_hash, "quality_report_id": row.quality_report_id,
                            "started_at": row.started_at.isoformat(), "finished_at": row.finished_at.isoformat() if row.finished_at else None})
                    for row in rows]

    async def list_incidents(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self.sessions() as session:
            rows = await session.scalars(
                select(m.RepairIncident).order_by(m.RepairIncident.created_at.desc()).limit(min(max(limit, 1), 1000))
            )
            return [redact({"id": row.id, "run_id": row.run_id, "source_id": row.source_id,
                            "observation_id": row.observation_id, "artifact_hash": row.payload.get("artifact_hash"),
                            "category": row.category, "status": row.status, "created_at": row.created_at.isoformat(),
                            "detail": row.detail}) for row in rows]

    def get_manifest(self, relative_path: str) -> dict[str, Any]:
        """Read a manifest under the configured export directory, never arbitrary paths."""
        candidate = (self.manifest_root / relative_path).resolve()
        if self.manifest_root not in candidate.parents or candidate.suffix != ".json" or not candidate.name.endswith(".manifest.json"):
            raise ValueError("manifest path must be a .manifest.json file below manifest_root")
        with candidate.open("r", encoding="utf-8") as handle:
            return redact(json.load(handle))
