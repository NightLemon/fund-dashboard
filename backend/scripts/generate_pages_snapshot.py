"""Generate the public, read-only GitHub Pages fund snapshot from crawler facts."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.models import crawler as m


SOURCE = "fund-intelligence-lab"
SCHEMA_VERSION = 1
QUALITY_FLAGS = ["published_nav", "no_realtime_estimate"]
FUND_CODE = re.compile(r"^[0-9]{6}$")


@dataclass(frozen=True)
class FundMetadata:
    code: str
    name: str
    fund_type: str | None


class SnapshotExportError(ValueError):
    """The selected crawler evidence cannot safely form a public snapshot."""


def _canonical_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return _utc(value).isoformat().replace("+00:00", "Z")


def _parse_fund(value: str) -> FundMetadata:
    parts = value.split("|")
    if len(parts) != 3:
        raise SnapshotExportError("--fund 必须是 CODE|NAME|TYPE")
    code, name, fund_type = (part.strip() for part in parts)
    if not FUND_CODE.fullmatch(code):
        raise SnapshotExportError(f"基金代码无效：{code!r}")
    if not name:
        raise SnapshotExportError(f"基金 {code} 缺少名称")
    return FundMetadata(code=code, name=name, fund_type=fund_type or None)


def parse_funds(values: Iterable[str]) -> list[FundMetadata]:
    funds = [_parse_fund(value) for value in values]
    if not funds:
        raise SnapshotExportError("至少需要一个 --fund")
    codes = [fund.code for fund in funds]
    if len(codes) != len(set(codes)):
        raise SnapshotExportError("--fund 中存在重复基金代码")
    return sorted(funds, key=lambda fund: fund.code)


def _validate_metadata(fund: FundMetadata) -> FundMetadata:
    if not isinstance(fund, FundMetadata):
        raise SnapshotExportError("基金元数据必须是 FundMetadata")
    if not isinstance(fund.code, str) or not FUND_CODE.fullmatch(fund.code):
        raise SnapshotExportError(f"基金代码无效：{fund.code!r}")
    if not isinstance(fund.name, str) or not fund.name.strip():
        raise SnapshotExportError(f"基金 {fund.code} 缺少名称")
    if fund.fund_type is not None and not isinstance(fund.fund_type, str):
        raise SnapshotExportError(f"基金 {fund.code} 的类型无效")
    return FundMetadata(fund.code, fund.name.strip(), fund.fund_type.strip() if fund.fund_type and fund.fund_type.strip() else None)


def _target_code(target: str) -> str | None:
    """Accept exactly the crawler's raw six-digit target or pingzhongdata URL."""
    if FUND_CODE.fullmatch(target):
        return target
    name = urlsplit(target).path.rsplit("/", 1)[-1]
    match = re.fullmatch(r"([0-9]{6})(?:\.js)?", name)
    return match.group(1) if match else None


def _finite_number(value: Any, field: str, *, positive: bool = False, nullable: bool = False) -> float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SnapshotExportError(f"{field} 必须是有限数值")
    result = float(value)
    if positive and result <= 0:
        raise SnapshotExportError(f"{field} 必须大于 0")
    return result


def _record_date(value: Any, code: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise SnapshotExportError(f"基金 {code} 的净值日期无效")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SnapshotExportError(f"基金 {code} 的净值日期无效") from exc


def _fund_view(metadata: FundMetadata, payload: Any, captured_at: datetime, run_id: str, now: datetime) -> tuple[date, dict[str, Any]]:
    if not isinstance(payload, dict):
        raise SnapshotExportError(f"基金 {metadata.code} 的规范化记录不是对象")
    captured_at = _utc(captured_at)
    if captured_at > now:
        raise SnapshotExportError(f"基金 {metadata.code} 的观测时间在未来")
    nav_date = _record_date(payload.get("date"), metadata.code)
    if nav_date > now.date():
        raise SnapshotExportError(f"基金 {metadata.code} 的净值日期在未来")
    base_nav = _finite_number(payload.get("unit_nav"), f"基金 {metadata.code} 的单位净值", positive=True)
    change = _finite_number(payload.get("daily_change_pct"), f"基金 {metadata.code} 的日涨跌", nullable=True)
    return nav_date, {
        "code": metadata.code,
        "name": metadata.name,
        "fund_type": metadata.fund_type,
        "base_nav": base_nav,
        "base_nav_date": nav_date.isoformat(),
        "published_change_pct": change,
        "estimated_nav": None,
        "estimated_change_pct": None,
        "updated_at": None,
        "data_source": "eastmoney-history",
        "is_degraded": True,
        "data_message": "展示基金已公布净值；版本化快照为非实时数据，不提供实时估值。",
        "as_of": _timestamp(captured_at),
        "quality_flags": list(QUALITY_FLAGS),
        "provenance": {"run_ids": [run_id]},
    }


async def _accepted_rows(sessions: async_sessionmaker[AsyncSession]):
    statement = (
        select(m.NormalizedRecord, m.ArtifactObservation, m.CrawlRun)
        .join(m.QualityReport, m.NormalizedRecord.quality_report_id == m.QualityReport.id)
        .join(m.ArtifactObservation, m.QualityReport.observation_id == m.ArtifactObservation.id)
        .join(m.CrawlRun, m.ArtifactObservation.run_id == m.CrawlRun.id)
        .where(
            m.NormalizedRecord.source_id == "fund_nav",
            m.QualityReport.source_id == "fund_nav",
            m.QualityReport.status == "accepted",
            m.ArtifactObservation.source_id == "fund_nav",
            m.CrawlRun.source_id == "fund_nav",
            m.CrawlRun.status == "succeeded",
        )
    )
    async with sessions() as session:
        return (await session.execute(statement)).tuples().all()


def _dataset_version(funds: list[dict[str, Any]]) -> str:
    content = {"schema_version": SCHEMA_VERSION, "source": SOURCE, "funds": funds}
    return "sha256:" + hashlib.sha256(_canonical_json(content)).hexdigest()


def _atomic_write(path: Path, content: bytes) -> None:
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


async def generate_pages_snapshot(
    sessions: async_sessionmaker[AsyncSession], output: str | Path, funds: Iterable[FundMetadata], *,
    generated_at: datetime | None = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Write one validated public snapshot without mutating the crawler database."""
    metadata = sorted((_validate_metadata(fund) for fund in funds), key=lambda fund: fund.code)
    codes = [fund.code for fund in metadata]
    if not metadata:
        raise SnapshotExportError("至少需要一个基金元数据")
    if len(codes) != len(set(codes)):
        raise SnapshotExportError("基金元数据存在重复代码")
    current = _utc(now or datetime.now(timezone.utc))
    emitted_at = _utc(generated_at or current)
    if emitted_at > current:
        raise SnapshotExportError("生成时间不能晚于当前时间")
    requested = {fund.code: fund for fund in metadata}
    candidates: dict[str, list[tuple[date, datetime, str, str, dict[str, Any]]]] = {code: [] for code in requested}
    for record, observation, run in await _accepted_rows(sessions):
        code = _target_code(run.canonical_target)
        if code not in requested:
            continue
        nav_date, view = _fund_view(requested[code], record.payload, observation.captured_at, run.id, current)
        candidates[code].append((nav_date, _utc(observation.captured_at), run.id, record.id, view))

    missing = [code for code, rows in candidates.items() if not rows]
    if missing:
        raise SnapshotExportError(f"缺少已接受的 fund_nav 数据：{', '.join(missing)}")

    selected = []
    for code in sorted(candidates):
        # Newest published NAV wins; deterministic evidence fields resolve same-date ties.
        _, _, _, _, view = max(candidates[code], key=lambda row: row[:4])
        selected.append(view)
    dataset = {
        "schema_version": SCHEMA_VERSION,
        "dataset_version": _dataset_version(selected),
        "generated_at": _timestamp(emitted_at),
        "source": SOURCE,
        "funds": selected,
    }
    _atomic_write(Path(output), _canonical_json(dataset))
    return dataset


def _parse_timestamp(value: str) -> datetime:
    try:
        return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("时间必须是 ISO-8601 格式") from exc


def _arguments(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="从已接受的 crawler NAV 事实生成脱敏 Pages 快照")
    parser.add_argument("--output", required=True)
    parser.add_argument("--fund", action="append", required=True, metavar="CODE|NAME|TYPE")
    parser.add_argument("--database-url", default=settings.database_url)
    parser.add_argument("--generated-at", type=_parse_timestamp)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = _arguments(argv)
    funds = parse_funds(args.fund)

    async def run() -> dict[str, Any]:
        engine = create_async_engine(args.database_url)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            return await generate_pages_snapshot(sessions, args.output, funds, generated_at=args.generated_at)
        finally:
            await engine.dispose()

    print(json.dumps(asyncio.run(run()), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":  # pragma: no cover - command-line entry point
    raise SystemExit(main())
