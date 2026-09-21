"""Run the allowlisted local Playwright lab and persist replayable evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.crawler.artifacts import LocalArtifactStore
from app.crawler.browser import PlaywrightFetcher
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.repository import SqlAlchemyCrawlerRepository
from app.database import Base
from app.models import crawler as _crawler_models  # noqa: F401


async def check(url: str, output_dir: Path) -> dict:
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{(output_dir / 'browser.sqlite3').as_posix()}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        repository = SqlAlchemyCrawlerRepository(async_sessionmaker(engine, expire_on_commit=False))
        pipeline = CrawlerPipeline(
            PlaywrightFetcher(), repository, LocalArtifactStore(output_dir / "artifacts")
        )
        result = await pipeline.run("local_dynamic_lab", url, "manual-browser-lab-v1")
        report = {
            "status": "pass" if result.run and result.run.status.value == "succeeded" else "fail",
            "run_id": result.run.id if result.run else None,
            "run_status": result.run.status.value if result.run else None,
            "observation_id": result.observation.id if result.observation else None,
            "artifact_hash": result.artifact.artifact_hash if result.artifact else None,
            "parser_version": result.quality_report.parser_version if result.quality_report else None,
            "schema_version": result.quality_report.schema_version if result.quality_report else None,
            "quality": result.quality_report.model_dump(mode="json") if result.quality_report else None,
            "records": [record.payload for record in result.records],
            "evidence_scope": "localhost Playwright dynamic/lazy/iframe rendering; not a public source",
            "database_path": str(output_dir / "browser.sqlite3"),
            "artifact_root": str(output_dir / "artifacts"),
        }
        (output_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report
    finally:
        await engine.dispose()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8088/")
    parser.add_argument("--output-dir", type=Path, default=Path(".harness/dynamic-lab"))
    args = parser.parse_args(argv)
    report = asyncio.run(check(args.url, args.output_dir))
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
