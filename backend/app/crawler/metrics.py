"""Bounded-cardinality metrics; labels never contain URLs, credentials or run IDs."""
from prometheus_client import Counter, Histogram

RUNS = Counter("crawler_runs_total", "Terminal crawler executions", ("source", "status"))
LATENCY = Histogram("crawler_run_duration_seconds", "Run duration including queue time", ("source",))
QUALITY = Counter("crawler_quality_total", "Quality evaluation outcomes", ("source", "status"))
RETRIES = Counter("crawler_retries_total", "Transport retries", ("source", "category"))


def record_result(run, report):
    RUNS.labels(run.source_id, run.status.value).inc()
    if run.finished_at:
        LATENCY.labels(run.source_id).observe(max(0, (run.finished_at - run.started_at).total_seconds()))
    if report:
        QUALITY.labels(run.source_id, report.status.value).inc()
