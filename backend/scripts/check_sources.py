"""Explicit live canaries with a separate local database and immutable artifacts.

The default codes are 005918 and 003095. No external request or evidence directory
is created without --live. Reviewed index quotes can support a tracking-index
proxy; holdings remain inputs only until stock quote artifacts are available.
"""

import argparse
import asyncio
import calendar
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.crawler.adapters import HttpFetcher
from app.crawler.artifacts import LocalArtifactStore
from app.crawler.contracts import RunStatus, utc_now
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.registry import INDEX_QUOTE_SECIDS, get_source
from app.crawler.repository import SqlAlchemyCrawlerRepository
from app.database import Base
from app.models import crawler as crawler_models  # Register only; never initialize the application's DB.
from app.utils.market_calendar import previous_trading_date


DEFAULT_CODES = ("005918", "003095")
CHINA = timezone(timedelta(hours=8))
SOURCE_ORDER = ("fundgz", "fund_nav", "tracking_index", "fund_holdings")
FIELD_PROVENANCE = {
    "index_quote": {"symbol": "v_symbol assignment identity", "code": "Tencent full quote slot 2",
                    "name": "Tencent full quote slot 1", "raw_latest": "Tencent full quote slot 3",
                    "raw_previous": "Tencent full quote slot 4", "change_pct": "Tencent full quote slot 32",
                    "as_of": "Tencent full quote slot 30 (YYYYMMDDHHMMSS China time)"},
    "fundgz": {"code": "fundcode", "name": "name", "published_nav": "dwjz", "published_date": "jzrq",
               "estimated_nav": "gsz", "estimated_change_pct": "gszzl", "as_of": "gztime"},
    "fund_nav": {"date": "Data_netWorthTrend[].x (China date)", "unit_nav": "Data_netWorthTrend[].y",
                 "cumulative_nav": "Data_ACWorthTrend[]", "daily_change_pct": "Data_netWorthTrend[].equityReturn"},
    "tracking_index": {"tracking_index_name": "跟踪标的 table cell"},
    "fund_holdings": {"quarter": "latest h4 disclosure heading", "stock_code": "股票代码", "stock_name": "股票名称",
                      "weight_pct": "占净值比例", "shares_held": "持股数 (ten-thousand shares)",
                      "market_value": "持仓市值 (upstream currency units)"},
}


def fund_code(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{6}", value):
        raise argparse.ArgumentTypeError("Fund codes must contain exactly six digits")
    return value


def _as_of(source_id: str, rows: list[dict]):
    if not rows:
        return None, None
    if source_id in {"fundgz", "index_quote"}:
        raw = rows[0]["as_of"]
        return raw, datetime.fromisoformat(raw)
    if source_id == "fund_nav":
        raw = max(row["date"] for row in rows)
        return raw, datetime.combine(date.fromisoformat(raw), datetime.min.time(), tzinfo=CHINA)
    if source_id == "fund_holdings":
        raw = max(row["quarter"] for row in rows)
        match = re.fullmatch(r"([0-9]{4})Q([1-4])", raw)
        if match:
            year, month = int(match[1]), int(match[2]) * 3
            return raw, datetime(year, month, calendar.monthrange(year, month)[1], tzinfo=CHINA)
    return None, None


def step_evidence(code: str, source_id: str, result) -> dict:
    run, observation, quality = result.run, result.observation, result.quality_report
    source = get_source(source_id)
    rows = [record.payload for record in result.records]
    as_of, stamp = _as_of(source_id, rows)
    captured = observation.captured_at if observation else None
    reasons, checks = [], []
    if run.error_category:
        reasons.append(run.error_category.value)
    if quality and quality.issues:
        reasons.extend(f"quality:{issue.rule}" for issue in quality.issues)
    if source_id == "fundgz" and rows:
        if len(rows) != 1 or rows[0]["code"] != code:
            checks.append("response_code_mismatch")
        if captured and stamp.date() != captured.astimezone(CHINA).date():
            checks.append("estimate_not_from_capture_day")
    if source_id == "index_quote" and rows and captured and stamp.date() != captured.astimezone(CHINA).date():
        checks.append("quote_not_from_capture_day")
    if source_id == "fund_holdings" and rows and captured:
        if any(row["quarter"][:4] != str(captured.astimezone(CHINA).year) for row in rows):
            checks.append("unexpected_requested_disclosure_year")
    if captured and stamp and stamp > captured:
        checks.append("source_time_in_future")
    if source_id == "tracking_index" and not rows and run.status == RunStatus.SUCCEEDED:
        reasons.append("no_tracking_index_disclosed")
    if source_id == "fund_holdings" and not rows and run.status == RunStatus.SUCCEEDED:
        reasons.append("no_holdings_disclosed_for_requested_year")
    reasons.extend(checks)
    passed = run.status == RunStatus.SUCCEEDED and not checks
    if source_id in {"fundgz", "index_quote"}:
        sample = rows[0] if rows else None
    elif source_id == "fund_nav":
        sample = max(rows, key=lambda row: row["date"]) if rows else None
    else:
        sample = rows[:3]
    previous_date = previous_trading_date(captured) if source_id == "fund_nav" and captured else None
    previous_nav = [row for row in rows if previous_date and row["date"] == previous_date]
    return {
        "event": "step", "fund_code": code, "source_id": source_id,
        "status": "pass" if passed else "blocked" if run.status == RunStatus.BLOCKED else "fail",
        "run_status": run.status.value, "run_id": run.id, "observation_id": run.observation_id,
        "artifact_hash": run.artifact_hash, "canonical_target": run.canonical_target,
        "domain": urlsplit(run.canonical_target).hostname, "parser_version": run.parser_version,
        "schema_version": run.schema_version, "registry_version": source.registry_version,
        "started_at": run.started_at.isoformat(), "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "started_at_china": run.started_at.astimezone(CHINA).isoformat(),
        "finished_at_china": run.finished_at.astimezone(CHINA).isoformat() if run.finished_at else None,
        "captured_at": captured.isoformat() if captured else None,
        "captured_at_china": captured.astimezone(CHINA).isoformat() if captured else None,
        "as_of": as_of, "as_of_timestamp": stamp.isoformat() if stamp else None,
        "as_of_basis": "disclosure_quarter_end_derived" if source_id == "fund_holdings" else "source_business_date" if source_id == "fund_nav" else "source_timestamp" if source_id in {"fundgz", "index_quote"} else "undated_metadata",
        "http_status": observation.status_code if observation else None,
        "content_type": observation.content_type if observation else None,
        "quality": quality.model_dump(mode="json") if quality else None,
        "freshness": {"age_seconds": (captured - stamp).total_seconds() if captured and stamp else None,
                      "max_age_seconds": source.quality.max_age_seconds,
                      "rule_configured": bool(source.quality.freshness_field),
                      "note": "undated metadata" if source_id == "tracking_index" else None},
        "canary_checks": checks, "degradation_reasons": sorted(set(reasons)),
        "record_count": len(rows), "sample": sample,
        "previous_day_nav": max(previous_nav, key=lambda row: row["date"]) if previous_nav else None,
        "field_provenance": {field: {"source_field": path, "observation_id": run.observation_id,
                                      "artifact_hash": run.artifact_hash,
                                      "present_in_accepted_records": any(field in row for row in rows)}
                             for field, path in FIELD_PROVENANCE[source_id].items()},
    }


def resolve_tracking_index(step: dict) -> dict:
    """Reuse reviewed legacy name mapping; never infer a ticker from arbitrary HTML."""
    if step["status"] != "pass" or step["record_count"] != 1:
        return {"status": "not_run", "reason": "tracking_metadata_unavailable", "secid": None}
    from app.services.akshare_client import INDEX_NAME_TO_SECID
    name = step["sample"][0]["tracking_index_name"]
    info = INDEX_NAME_TO_SECID.get(name)
    if info is None:
        info = next((INDEX_NAME_TO_SECID[key] for key in sorted(INDEX_NAME_TO_SECID, key=len, reverse=True)
                     if key in name), None)
    if info is None:
        return {"status": "not_run", "reason": "tracking_name_not_mapped", "secid": None, "name": name}
    if info.secid not in INDEX_QUOTE_SECIDS:
        return {"status": "not_run", "reason": "index_quote_secid_not_supported", "secid": info.secid, "name": name}
    return {"status": "resolved", "reason": None, "secid": info.secid, "name": name}


def _evidence_gaps(steps: list[dict]) -> list[str]:
    """Validate evidence links without demanding an artifact for transport failure."""
    gaps = []
    for step in steps:
        source_id = step["source_id"]
        for field in ("run_id", "canonical_target", "parser_version", "schema_version", "registry_version",
                      "started_at", "finished_at", "run_status"):
            if not step.get(field):
                gaps.append(f"{source_id}:{field}")
        if step["status"] != "pass" and not step.get("degradation_reasons"):
            gaps.append(f"{source_id}:failure_reason")
        # A request that failed before receiving a response has no raw artifact.
        # Its completed run and explicit reason are the available failure evidence.
        has_response = step.get("http_status") is not None
        if step["status"] == "pass" or has_response:
            for field in ("observation_id", "artifact_hash", "captured_at", "http_status"):
                if not step.get(field):
                    gaps.append(f"{source_id}:{field}")
        if step["status"] == "pass":
            if not step.get("quality") or step["quality"].get("status") != "accepted":
                gaps.append(f"{source_id}:accepted_quality")
            if step["record_count"] and source_id != "tracking_index":
                if not step.get("as_of_timestamp") or step.get("freshness", {}).get("age_seconds") is None:
                    gaps.append(f"{source_id}:business_time")
        for field in FIELD_PROVENANCE[source_id]:
            provenance = step.get("field_provenance", {}).get(field, {})
            if (not provenance.get("source_field")
                    or provenance.get("observation_id") != step.get("observation_id")
                    or provenance.get("artifact_hash") != step.get("artifact_hash")
                    or not isinstance(provenance.get("present_in_accepted_records"), bool)):
                gaps.append(f"{source_id}:provenance:{field}")
    return sorted(set(gaps))


def canary_evidence(code: str, steps: list[dict]) -> dict:
    lookup = {step["source_id"]: step for step in steps}
    direct, nav, tracking, holdings = (lookup[name] for name in SOURCE_ORDER)
    quote = lookup.get("index_quote")
    resolution = tracking.get("index_resolution", resolve_tracking_index(tracking))
    direct_ok = direct["status"] == "pass" and direct["record_count"] == 1
    base_available = nav["status"] == "pass" and nav["record_count"] > 0
    fallback_inputs = base_available and any(step["status"] == "pass" and step["record_count"] > 0
                                            for step in (tracking, holdings))
    model = {"status": "not_run", "method": "tracking_index_proxy", "input_run_ids": [], "as_of": None,
             "coverage_pct": None, "quality_flags": [], "estimated_nav": None,
             "reason": "upstream_estimate_available" if direct_ok else resolution.get("reason") or "index_quote_unavailable"}
    if not direct_ok and base_available and quote and quote["status"] == "pass" and quote["record_count"] == 1:
        base = nav.get("previous_day_nav")
        latest = quote["sample"]
        quote_time = datetime.fromisoformat(latest["as_of"]).astimezone(CHINA)
        expected_base_date = previous_trading_date(quote_time)
        model["expected_base_nav_date"] = expected_base_date
        if nav["sample"]["date"] >= quote_time.date().isoformat():
            model["reason"] = "official_nav_already_published_for_quote_day"
        elif base and base["date"] != expected_base_date:
            model["reason"] = "previous_trading_day_nav_unavailable"
        elif base and resolution["status"] == "resolved":
            estimate = base["unit_nav"] * (1 + latest["change_pct"] / 100)
            rounded = round(estimate, 4)
            if math.isfinite(rounded) and rounded > 0:
                model = {"status": "pass", "method": "tracking_index_proxy",
                         "input_run_ids": [nav["run_id"], tracking["run_id"], quote["run_id"]],
                         "as_of": latest["as_of"], "coverage_pct": 100.0,
                         "coverage_basis": "100_percent_tracking_index_proxy_exposure_not_holdings_coverage",
                         "quality_flags": ["model_estimate", "tracking_index_proxy", "not_official_nav", "not_holdings_coverage"],
                         "estimated_nav": rounded, "estimated_change_pct": latest["change_pct"],
                         "base_nav": base["unit_nav"], "base_nav_date": base["date"],
                         "expected_base_nav_date": expected_base_date,
                         "secid": resolution["secid"], "reason": None}
            else:
                model["reason"] = "invalid_model_output"
        else:
            model["reason"] = "previous_trading_day_nav_unavailable"
    if not base_available and not direct_ok:
        model["reason"] = "published_nav_unavailable"
    normal_ok = direct_ok or model["status"] == "pass"
    state = "normal" if normal_ok else "degraded" if fallback_inputs else "unavailable"
    evidence_gaps = _evidence_gaps(steps)
    failures = []
    if not base_available:
        failures.append("published_nav_unavailable")
    if code == "005918" and state != "normal":
        failures.append("normal_estimate_required")
    elif state == "unavailable":
        failures.append("normal_estimate_and_fallback_inputs_unavailable")
    if evidence_gaps:
        failures.append("incomplete_evidence")
        if model["status"] == "pass":
            model["status"] = "fail"
            model["reason"] = "incomplete_evidence"
    contract_status = "fail" if failures else "pass"
    return {
        "event": "canary", "fund_code": code, "status": contract_status,
        "contract_status": contract_status, "observed_state": state,
        "contract_policy": "normal_required" if code == "005918" else "normal_or_documented_fallback",
        "contract_failures": failures, "evidence_complete": not evidence_gaps, "evidence_gaps": evidence_gaps,
        "normal_estimate": {"status": "pass" if normal_ok and not evidence_gaps else "fail",
                            "source_id": "fundgz" if direct_ok else "index_quote" if model["status"] == "pass" else None,
                            "method": "fundgz_upstream_estimate" if direct_ok else model["method"] if normal_ok else None,
                            "estimate_kind": "upstream_estimate_not_official_nav" if direct_ok else "tracking_index_proxy_not_official_nav",
                            "observation_id": direct["observation_id"] if direct_ok else quote["observation_id"] if quote else None,
                            "input_run_ids": [direct["run_id"]] if direct_ok else model["input_run_ids"],
                            "coverage_pct": None if direct_ok else model["coverage_pct"],
                            "quality_flags": ["upstream_estimate", "not_official_nav"] if direct_ok else model["quality_flags"],
                            "estimated_nav": direct["sample"]["estimated_nav"] if direct_ok else model["estimated_nav"],
                            "as_of": direct["as_of"] if direct_ok else model["as_of"]},
        "fallback_chain": [{"stage": label, "source_id": source_id, "status": lookup[source_id]["status"],
                            "record_count": lookup[source_id]["record_count"],
                            "observation_id": lookup[source_id]["observation_id"],
                            "degradation_reasons": lookup[source_id]["degradation_reasons"]}
                           for label, source_id in (("JSONP", "fundgz"), ("tracking", "tracking_index"),
                                                    ("index_quote", "index_quote"), ("holdings", "fund_holdings"))
                           if source_id in lookup],
        "published_nav_available": base_available,
        "fallback_inputs_available": fallback_inputs,
        "index_resolution": resolution,
        "model_estimate": model,
        "holdings_model": {"status": "not_run", "reason": "stock_quotes_not_migrated_to_crawler_artifacts"},
        "degradation_reasons": sorted({reason for step in steps for reason in step["degradation_reasons"]}),
    }


async def run_canaries(pipeline, codes=DEFAULT_CODES, *, schedule_slot: str, interval_seconds: float = 2,
                       sleep=asyncio.sleep, emit=None) -> dict:
    if not math.isfinite(interval_seconds) or interval_seconds < 2:
        raise ValueError("Canary requests must be separated by at least two seconds")
    codes = list(dict.fromkeys(fund_code(code) for code in codes))
    if not codes:
        raise ValueError("At least one canary code is required")
    steps, canaries = [], []
    for code in codes:
        code_steps = []
        async def collect(source_id, target):
            if steps:
                await sleep(interval_seconds)
            result = await pipeline.run(source_id, target, schedule_slot)
            evidence = step_evidence(code, source_id, result)
            if source_id == "tracking_index":
                evidence["index_resolution"] = resolve_tracking_index(evidence)
            steps.append(evidence)
            code_steps.append(evidence)
            if emit:
                emit(evidence)
            return evidence
        for source_id in SOURCE_ORDER:
            year = str(pipeline.clock().astimezone(CHINA).year)
            evidence = await collect(source_id, f"{code}/{year}" if source_id == "fund_holdings" else code)
            if source_id == "tracking_index" and evidence["index_resolution"]["status"] == "resolved":
                await collect("index_quote", evidence["index_resolution"]["secid"])
        summary = canary_evidence(code, code_steps)
        canaries.append(summary)
        if emit:
            emit(summary)
    # A documented fallback is an accepted canary outcome, not a successful
    # upstream estimate. Preserve failed steps while evaluating the contract.
    failed = any(item["contract_status"] != "pass" for item in canaries)
    return {"event": "summary", "status": "fail" if failed else "pass", "exit_code": int(failed),
            "schedule_slot": schedule_slot, "codes": codes, "steps": steps, "canaries": canaries,
            "evidence_scope": "source_fetch_parse_quality; optional tracking_index_proxy; holdings model not run"}


async def run_live(codes, output_dir: Path, interval_seconds: float, schedule_slot: str | None = None) -> dict:
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    database_path = output_dir / "canary.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path.as_posix()}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        repository = SqlAlchemyCrawlerRepository(async_sessionmaker(engine, expire_on_commit=False))
        pipeline = CrawlerPipeline(HttpFetcher(), repository, LocalArtifactStore(output_dir / "artifacts"))
        report = await run_canaries(pipeline, codes, schedule_slot=schedule_slot or utc_now().isoformat(),
                                   interval_seconds=interval_seconds,
                                   emit=lambda record: print(json.dumps(record, ensure_ascii=False, allow_nan=False)))
        report["database_path"] = str(database_path)
        report["artifact_root"] = str(output_dir / "artifacts")
        path = output_dir / f"report-{uuid4().hex}.json"
        report["report_path"] = str(path)
        path.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
        print(json.dumps({key: value for key, value in report.items() if key not in ("steps", "canaries")}, ensure_ascii=False))
        return report
    finally:
        await engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly allow read-only requests to registered public sources")
    parser.add_argument("--codes", nargs="+", type=fund_code, default=list(DEFAULT_CODES))
    parser.add_argument("--output-dir", type=Path, default=Path("data/canary") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    parser.add_argument("--interval", type=float, default=2.0, help="Seconds between steps (minimum 2)")
    parser.add_argument("--schedule-slot", help="Explicit fetch identity; reuse to inspect an existing canary run without refetching")
    args = parser.parse_args(argv)
    if not args.live:
        parser.error("Pass --live to explicitly enable external requests and local evidence persistence")
    if not math.isfinite(args.interval) or args.interval < 2:
        parser.error("--interval must be finite and at least 2 seconds")
    try:
        report = asyncio.run(run_live(args.codes, args.output_dir, args.interval, args.schedule_slot))
    except Exception as exc:
        print(json.dumps({"event": "fatal", "status": "fail", "error_type": type(exc).__name__,
                          "output_dir": str(args.output_dir.resolve()),
                          "reason": "Canary did not complete; inspect saved runs and observations"}))
        return 1
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
