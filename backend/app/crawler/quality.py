"""Deterministic quality evaluation anchored to capture time, never replay time."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from typing import Any

from app.crawler.contracts import QualityIssue, QualityReport, QualityStatus, SourceDefinition


def stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def record_key(row: dict[str, Any], source: SourceDefinition) -> str:
    value = [row.get(field) for field in source.quality.unique_fields] if source.quality.unique_fields else row
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()


def evaluate_quality(records: list[dict[str, Any]], source: SourceDefinition, artifact_hash: str,
                     evaluated_at: datetime, parser_version: str, schema_version: str) -> QualityReport:
    rules, issues, seen, timestamps = source.quality, [], set(), []
    if not records and not rules.allow_empty:
        issues.append(QualityIssue(rule="required", message="Dataset must not be empty"))
    for index, row in enumerate(records):
        for field in rules.required_fields:
            if row.get(field) is None or isinstance(row.get(field), str) and not row[field].strip():
                issues.append(QualityIssue(rule="required", row=index, field=field, message="Required value is missing"))
        key = record_key(row, source)
        if key in seen:
            issues.append(QualityIssue(rule="duplicate", row=index, message="Duplicate record identity"))
        seen.add(key)
        for field, (lower, upper) in rules.numeric_ranges.items():
            value = row.get(field)
            if value is None:
                continue
            valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            if not valid or lower is not None and value < lower or upper is not None and value > upper:
                issues.append(QualityIssue(rule="range", row=index, field=field, message="Value is outside the allowed range"))
        if rules.freshness_field:
            try:
                raw = row[rules.freshness_field]
                # Source date-only fields are China-local midnight; explicit offsets win.
                value = datetime.fromisoformat(str(raw))
                if value.tzinfo is None:
                    value = value.replace(tzinfo=timezone(timedelta(hours=8)))
                timestamps.append(value)
                if rules.require_capture_day and value.astimezone(timezone(timedelta(hours=8))).date() != evaluated_at.astimezone(timezone(timedelta(hours=8))).date():
                    issues.append(QualityIssue(rule="freshness", row=index, field=rules.freshness_field,
                                               message="Source timestamp is not from the China capture day"))
                if value > evaluated_at:
                    issues.append(QualityIssue(rule="freshness", row=index, field=rules.freshness_field,
                                               message="Source timestamp is in the future"))
            except (ValueError, TypeError, KeyError):
                issues.append(QualityIssue(rule="freshness", row=index, field=rules.freshness_field,
                                           message="Source timestamp is missing or invalid"))
    if timestamps and rules.max_age_seconds is not None and (evaluated_at - max(timestamps)).total_seconds() > rules.max_age_seconds:
        issues.append(QualityIssue(rule="freshness", field=rules.freshness_field, message="Newest source record is stale"))
    return QualityReport(
        source_id=source.source_id, artifact_hash=artifact_hash, parser_version=parser_version,
        schema_version=schema_version, status=QualityStatus.REJECTED if issues else QualityStatus.ACCEPTED,
        record_count=len(records), issues=issues, evaluated_at=evaluated_at,
        output_hash=hashlib.sha256(stable_json(records).encode("utf-8")).hexdigest(),
    )
