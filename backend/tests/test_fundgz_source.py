"""Synthetic JSONP fixtures; these do not assert current public-source availability."""

import json

import pytest

from app.crawler.adapters import FundgzAdapter, HttpFetchResult, default_adapters
from app.crawler.contracts import ErrorCategory, RunStatus, SourceMode
from app.crawler.registry import canonicalize_target, get_source
from app.models import crawler as models
from tests.test_crawler_pipeline import env


def jsonp(code="005918", **changes):
    value = {"fundcode": code, "name": "合成基金", "jzrq": "2026-09-18", "dwjz": "1.1234",
             "gsz": "1.1356", "gszzl": "1.09", "gztime": "2026-09-21 10:30"}
    value.update(changes)
    return ("jsonpgz(" + json.dumps(value, ensure_ascii=False) + ");").encode("utf-8")


def test_fundgz_registry_and_strict_canonical_template():
    source, adapter = get_source("fundgz"), FundgzAdapter()
    assert source.mode == SourceMode.HTTP and source.allowed_domains == ("fundgz.1234567.com.cn",)
    assert source.parser_version == adapter.parser_version == "fundgz.v1"
    assert (source.source_id, source.parser_version, source.schema_version) in default_adapters()
    target = "https://fundgz.1234567.com.cn/js/005918.js"
    assert adapter.build_target("005918") == adapter.build_target(target) == target


@pytest.mark.parametrize("target", [
    "00591", "../005918", "https://fundgz.1234567.com.cn/other/005918.js",
    "https://fundgz.1234567.com.cn/js/005918.js?rt=1", "https://fundgz.1234567.com.cn/js/005918.js#x",
    "https://fundgz.1234567.com.cn/js/005918.js/another", "https://fundgz.1234567.com.cn/js/%3005918.js",
    "https://fundgz.1234567.com.cn/js/../005918.js", "http://fundgz.1234567.com.cn/js/005918.js",
    "https://fundgz.1234567.com.cn.evil.test/js/005918.js",
])
def test_fundgz_rejects_arbitrary_paths_and_code_injection(target):
    with pytest.raises(ValueError):
        FundgzAdapter().build_target(target)
    if target.startswith(("https://", "http://")):
        with pytest.raises(ValueError):
            canonicalize_target(get_source("fundgz"), target)


def test_strict_jsonp_decodes_fields_and_preserves_china_timestamp():
    row = FundgzAdapter().parse(jsonp(gszzl="-0.75"))[0]
    assert row == {"code": "005918", "name": "合成基金", "published_date": "2026-09-18", "published_nav": 1.1234,
                   "estimated_nav": 1.1356, "estimated_change_pct": -0.75, "as_of": "2026-09-21T10:30:00+08:00"}
    assert FundgzAdapter().parse(jsonp(gztime="2026-09-21 10:30:42"))[0]["as_of"].endswith("10:30:42+08:00")


@pytest.mark.parametrize("field,value", [
    ("fundcode", 5918), ("fundcode", "005918&x=1"), ("name", ""), ("name", None),
    ("dwjz", "0"), ("dwjz", "-1"), ("dwjz", True), ("dwjz", "1%"), ("gsz", "NaN"),
    ("gsz", "Infinity"), ("gsz", "1e9999"), ("gsz", None), ("gszzl", "NaN"), ("gszzl", "-101"),
    ("jzrq", "2026-02-30"), ("jzrq", "2026-9-18"), ("jzrq", "2026-09-22"),
    ("gztime", "2026-09-21 25:00"), ("gztime", "2026-09-21"), ("gztime", "2026-09-21T10:30Z"),
])
def test_fundgz_rejects_invalid_identity_numbers_and_dates(field, value):
    with pytest.raises(ValueError):
        FundgzAdapter().parse(jsonp(**{field: value}))


@pytest.mark.parametrize("body", [
    b"jsonpgz();", b"jsonpgz(null);", b"jsonpgz([]);", b"jsonpgz({});",
    b"<html>service unavailable</html>", b"other({});", b"jsonpgz({});alert(1);",
    b"jsonpgz({} + run());", b"var x = jsonpgz({});", b'jsonpgz({"fundcode":"005918","fundcode":"003095"});',
    b'jsonpgz({"gsz":NaN});', b"jsonpgz({})", b"\xff",
])
def test_fundgz_requires_one_json_object_callback_without_javascript(body):
    with pytest.raises(ValueError):
        FundgzAdapter().parse(body)


async def test_pipeline_rejects_wrong_target_without_poisoning_shared_parse_cache(env):
    body = jsonp(code="005918")
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, body), HttpFetchResult(200, body)])
    rejected = await pipeline.run("fundgz", "003095", "wrong-target")
    assert rejected.run.status == RunStatus.FAILED and rejected.run.error_category == ErrorCategory.PARSE
    assert rejected.quality_report.status.value == "parse_failed" and rejected.records == []
    assert rejected.quality_report.issues[0].rule == "target_binding"
    assert rejected.observation and env.store.read(rejected.artifact.artifact_hash) == body
    assert (await env.repo.list_incidents())[0].category == ErrorCategory.PARSE
    accepted = await pipeline.run("fundgz", "005918", "right-target")
    assert accepted.run.status == RunStatus.SUCCEEDED and accepted.cached
    assert accepted.records[0].payload["code"] == "005918"
    assert accepted.artifact.artifact_hash == rejected.artifact.artifact_hash
    assert await env.count(models.ParseBatch) == await env.count(models.RawArtifact) == 1
    assert await env.count(models.ArtifactObservation) == 2 and len(fetcher.calls) == 2
    replay = await pipeline.replay(rejected.observation.id)
    assert replay.records == [] and replay.quality_report.issues[0].rule == "target_binding"
