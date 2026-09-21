"""Public ingestion contracts, independent from the HTTP and database runtimes."""

from datetime import datetime, timezone
from enum import StrEnum
import re
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def identifier() -> str:
    return str(uuid4())


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    REJECTED = "rejected"


class SourceMode(StrEnum):
    HTTP = "http"
    BROWSER = "browser"


class ErrorCategory(StrEnum):
    AUTH = "auth"
    CAPTCHA = "captcha"
    RATE_LIMIT = "rate_limit"
    SERVER = "server"
    TIMEOUT = "timeout"
    TRANSPORT = "transport"
    HTTP = "http"
    PARSE = "parse"
    QUALITY = "quality"
    POLICY = "policy"
    STORAGE = "storage"
    INTERNAL = "internal"


class QualityStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    PARSE_FAILED = "parse_failed"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class QualityRules(Contract):
    required_fields: tuple[str, ...] = ()
    unique_fields: tuple[str, ...] = ()
    numeric_ranges: dict[str, tuple[float | None, float | None]] = Field(default_factory=dict)
    freshness_field: str | None = None
    max_age_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    require_capture_day: bool = False
    # For history feeds, freshness is measured on the newest record, not each row.
    allow_empty: bool = False


class SourceDefinition(Contract):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    description: str
    mode: SourceMode = SourceMode.HTTP
    allowed_domains: tuple[str, ...]
    request_headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=12, gt=0, le=120, allow_inf_nan=False)
    requests_per_second: float = Field(default=0.5, gt=0, le=100, allow_inf_nan=False)
    burst: int = Field(default=1, ge=1, le=100)
    retention_days: int = Field(default=30, ge=1, le=3650)
    max_body_bytes: int = Field(default=10_000_000, ge=1, le=100_000_000)
    parser_version: str = Field(min_length=1, max_length=128)
    schema_version: str = Field(min_length=1, max_length=128)
    registry_version: str = "1"
    enabled: bool = True
    local_only: bool = False
    quality: QualityRules = Field(default_factory=QualityRules)

    @field_validator("request_headers")
    @classmethod
    def safe_request_headers(cls, headers: dict[str, str], info: ValidationInfo) -> dict[str, str]:
        allowed = {"accept", "accept-language", "user-agent", "referer"}
        result = {}
        for name, value in headers.items():
            key = name.lower()
            if key not in allowed or key in result or not value or not re.fullmatch(r"[\x20-\x7e]{1,512}", value):
                raise ValueError("Only bounded, non-sensitive static request headers are allowed")
            if key == "referer":
                try:
                    parts = urlsplit(value)
                    valid = (parts.scheme == "https" and parts.hostname in info.data.get("allowed_domains", ())
                             and parts.port in (None, 443) and not parts.username and not parts.password
                             and parts.path in ("", "/") and not parts.query and not parts.fragment)
                except ValueError:
                    valid = False
                if not valid:
                    raise ValueError("Referer must be an approved source origin without credentials")
            result[key] = value
        return result


class CrawlRun(Contract):
    id: str = Field(default_factory=identifier)
    source_id: str
    canonical_target: str
    schedule_slot: str = Field(min_length=1, max_length=128)
    parser_version: str
    schema_version: str
    status: RunStatus = RunStatus.QUEUED
    attempts: int = 0
    attempt_limit: int = 3
    generation: int = 0
    owner: str | None = None
    lease_expires_at: datetime | None = None
    observation_id: str | None = None
    artifact_hash: str | None = None
    quality_report_id: str | None = None
    error_category: ErrorCategory | None = None
    error_message: str | None = None
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None

    @field_validator("schedule_slot")
    @classmethod
    def nonblank_slot(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("schedule_slot must be nonblank without surrounding whitespace")
        return value


class RawArtifact(Contract):
    artifact_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    storage_path: str
    byte_size: int = Field(ge=0)


class ArtifactObservation(Contract):
    id: str = Field(default_factory=identifier)
    run_id: str
    attempt: int = Field(ge=1)
    artifact_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_id: str
    canonical_target: str
    content_type: str | None = None
    status_code: int = Field(ge=100, le=599)
    headers: dict[str, str] = Field(default_factory=dict)
    captured_at: datetime = Field(default_factory=utc_now)
    expires_at: datetime


class NormalizedRecord(Contract):
    id: str = Field(default_factory=identifier)
    quality_report_id: str
    source_id: str
    artifact_hash: str
    parser_version: str
    schema_version: str
    record_key: str
    payload: dict[str, Any]


class QualityIssue(Contract):
    rule: str
    field: str | None = None
    row: int | None = None
    message: str


class QualityReport(Contract):
    id: str = Field(default_factory=identifier)
    source_id: str
    artifact_hash: str
    observation_id: str | None = None
    parser_version: str
    schema_version: str
    status: QualityStatus
    record_count: int
    issues: list[QualityIssue] = Field(default_factory=list)
    evaluated_at: datetime
    output_hash: str | None = None


class RepairIncident(Contract):
    id: str = Field(default_factory=identifier)
    run_id: str
    source_id: str
    artifact_hash: str | None = None
    observation_id: str | None = None
    category: ErrorCategory
    detail: str
    requires_human: bool = True
    status: str = "open"
    created_at: datetime = Field(default_factory=utc_now)
    retain_until: datetime | None = None


class PipelineResult(Contract):
    run: CrawlRun | None = None
    artifact: RawArtifact | None = None
    observation: ArtifactObservation | None = None
    quality_report: QualityReport | None = None
    records: list[NormalizedRecord] = Field(default_factory=list)
    cached: bool = False
