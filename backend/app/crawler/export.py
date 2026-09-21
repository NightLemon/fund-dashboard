"""Read-only, reproducible exports of accepted crawler records."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.models import crawler as m

DATASET_VERSION = "crawler-normalized-v1"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _timestamp(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _atomic_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False)
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise


async def accepted_rows(sessions: async_sessionmaker[AsyncSession]) -> list[dict[str, Any]]:
    """Read accepted records and all provenance needed to reproduce their origin."""
    statement = (
        select(m.NormalizedRecord, m.QualityReport, m.ArtifactObservation, m.CrawlRun, m.RawArtifact)
        .join(m.QualityReport, m.NormalizedRecord.quality_report_id == m.QualityReport.id)
        .join(m.ArtifactObservation, m.QualityReport.observation_id == m.ArtifactObservation.id)
        .join(m.CrawlRun, m.ArtifactObservation.run_id == m.CrawlRun.id)
        .join(m.RawArtifact, m.ArtifactObservation.artifact_hash == m.RawArtifact.artifact_hash)
        .where(m.QualityReport.status == "accepted")
        .order_by(
            m.NormalizedRecord.source_id,
            m.NormalizedRecord.schema_version,
            m.NormalizedRecord.parser_version,
            m.NormalizedRecord.artifact_hash,
            m.NormalizedRecord.record_key,
            m.NormalizedRecord.id,
        )
    )
    async with sessions() as session:
        result = await session.execute(statement)
        rows: list[dict[str, Any]] = []
        for record, report, observation, run, artifact in result.tuples():
            rows.append({
                "record_key": record.record_key,
                "payload": record.payload,
                "provenance": {
                    "source_id": record.source_id,
                    "schema_version": record.schema_version,
                    "parser_version": record.parser_version,
                    "quality_report_id": report.id,
                    "run_id": run.id,
                    "observation_id": observation.id,
                    "artifact_hash": artifact.artifact_hash,
                    "captured_at": _timestamp(observation.captured_at),
                    "output_hash": report.payload.get("output_hash"),
                },
            })
    return rows


def _manifest(rows: list[dict[str, Any]], generated_at: datetime, dataset_version: str) -> dict[str, Any]:
    ndjson = b"".join((_json(row) + "\n").encode("utf-8") for row in rows)
    provenance = [row["provenance"] for row in rows]
    return {
        "dataset_version": dataset_version,
        "generated_at": generated_at.isoformat(),
        "record_count": len(rows),
        "sha256": hashlib.sha256(ndjson).hexdigest(),
        "provenance": provenance,
    }


def _write_parquet(path: Path, rows: list[dict[str, Any]]) -> None:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise RuntimeError("Parquet export requires the optional pyarrow dependency") from exc
    table = pa.table({
        "record_key": [row["record_key"] for row in rows],
        "payload_json": [_json(row["payload"]) for row in rows],
        "provenance_json": [_json(row["provenance"]) for row in rows],
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
        temp_path = Path(handle.name)
    try:
        pq.write_table(table, temp_path)
        os.replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


async def export_dataset(
    sessions: async_sessionmaker[AsyncSession], output: str | Path, *, format: str = "ndjson",
    generated_at: datetime | None = None, dataset_version: str = DATASET_VERSION,
) -> dict[str, Any]:
    """Export accepted records without mutating crawler state or the database."""
    if format not in {"ndjson", "parquet"}:
        raise ValueError("format must be ndjson or parquet")
    output_path = Path(output)
    rows = await accepted_rows(sessions)
    generated_at = generated_at or datetime.now(timezone.utc)
    manifest = _manifest(rows, generated_at, dataset_version)
    if format == "ndjson":
        _atomic_bytes(output_path, b"".join((_json(row) + "\n").encode("utf-8") for row in rows))
    else:
        _write_parquet(output_path, rows)
    manifest_path = output_path.with_name(f"{output_path.name}.manifest.json")
    _atomic_bytes(manifest_path, (_json(manifest) + "\n").encode("utf-8"))
    return {**manifest, "output": str(output_path), "manifest_path": str(manifest_path), "format": format}


def _arguments(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export accepted crawler records without writing the database")
    parser.add_argument("--output", required=True)
    parser.add_argument("--format", choices=("ndjson", "parquet"), default="ndjson")
    parser.add_argument("--database-url", default=settings.database_url)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = _arguments(argv)

    async def run() -> dict[str, Any]:
        engine = create_async_engine(args.database_url)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            return await export_dataset(sessions, args.output, format=args.format)
        finally:
            await engine.dispose()

    print(_json(asyncio.run(run())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
