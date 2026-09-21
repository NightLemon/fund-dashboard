"""Reviewed source policy, version controlled alongside parsers. No discovery crawl."""

import re
from types import MappingProxyType
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from app.crawler.contracts import QualityRules, SourceDefinition, SourceMode


class SourcePolicyError(ValueError):
    pass


# Reviewed numeric mainland secids from the existing tracking-name mapping.
# Overseas and alphanumeric codes need a separately evidenced quote contract.
INDEX_QUOTE_SECIDS = frozenset({
    "1.000300", "1.000905", "1.000852", "1.000016", "0.399006", "1.000688", "1.000903",
    "1.000906", "1.000922", "1.000510", "0.399001", "1.000001", "0.399997", "0.399808",
    "0.399933", "1.000932", "0.399986", "0.399967", "0.990001", "0.980017", "1.930931",
})
INDEX_QUOTE_SYMBOLS = MappingProxyType({secid: ("sh" if secid.startswith("1.") else "sz") + secid[2:]
                                      for secid in INDEX_QUOTE_SECIDS})


def _source(source_id: str, domain: str, description: str, quality: QualityRules, **kwargs):
    return SourceDefinition(
        source_id=source_id, description=description, allowed_domains=(domain,),
        parser_version=kwargs.pop("parser_version", f"{source_id}.v1"),
        schema_version=kwargs.pop("schema_version", f"{source_id}.v1"),
        quality=quality, **kwargs,
    )


SOURCE_REGISTRY = MappingProxyType({source.source_id: source for source in (
    _source("index_quote", "qt.gtimg.cn", "Tencent full same-day mainland index quote",
            QualityRules(required_fields=("code", "symbol", "name", "raw_latest", "raw_previous", "change_pct", "as_of"),
                         unique_fields=("code",), numeric_ranges={"raw_latest": (0, None), "raw_previous": (0, None),
                         "change_pct": (-100, None)}, freshness_field="as_of", max_age_seconds=86400,
                         require_capture_day=True), max_body_bytes=65536, registry_version="2",
            parser_version="index_quote.v2", schema_version="index_quote.v2"),
    _source("fundgz", "fundgz.1234567.com.cn", "Eastmoney public JSONP fund estimate (not official NAV)",
            QualityRules(required_fields=("code", "name", "published_nav", "published_date", "estimated_nav", "estimated_change_pct", "as_of"),
                         unique_fields=("code",), numeric_ranges={"published_nav": (0.00000001, None),
                         "estimated_nav": (0.00000001, None), "estimated_change_pct": (-100, None)},
                         freshness_field="as_of", max_age_seconds=86400), max_body_bytes=65536),
    _source("fund_catalog", "fund.eastmoney.com", "Eastmoney public fund catalog",
            QualityRules(required_fields=("code", "name"), unique_fields=("code",))),
    _source("fund_nav", "fund.eastmoney.com", "Eastmoney public historical NAV",
            QualityRules(required_fields=("date", "unit_nav"), unique_fields=("date",),
                         numeric_ranges={"unit_nav": (0.00000001, None),
                                         "cumulative_nav": (0.00000001, None)},
                         freshness_field="date", max_age_seconds=14 * 86400), registry_version="2",
            parser_version="fund_nav.v2", schema_version="fund_nav.v2"),
    _source("fund_holdings", "fundf10.eastmoney.com", "Eastmoney disclosed holdings",
            QualityRules(required_fields=("stock_code", "stock_name", "quarter", "weight_pct"),
                         unique_fields=("quarter", "stock_code"),
                         numeric_ranges={"weight_pct": (0, 100), "shares_held": (0, None),
                                         "market_value": (0, None)}, allow_empty=True),
            request_headers={"Referer": "https://fundf10.eastmoney.com/"}, registry_version="3",
            parser_version="fund_holdings.v2", schema_version="fund_holdings.v2"),
    _source("tracking_index", "fundf10.eastmoney.com", "Eastmoney tracking-index disclosure",
            QualityRules(required_fields=("tracking_index_name",),
                         unique_fields=("tracking_index_name",), allow_empty=True), registry_version="2",
            parser_version="tracking_index.v2", schema_version="tracking_index.v2"),
    SourceDefinition(source_id="local_dynamic_lab", description="Explicit local browser lab only",
                     allowed_domains=("127.0.0.1", "localhost", "::1", "dynamic-lab"), mode=SourceMode.BROWSER,
                     parser_version="local_dynamic_lab.v1", schema_version="local_dynamic_lab.v1",
                     requests_per_second=2, retention_days=7, local_only=True,
                     quality=QualityRules(required_fields=("id",), unique_fields=("id",))),
)})


def get_source(source_id: str) -> SourceDefinition:
    try:
        # Deep copies prevent a consumer mutating a nested policy globally.
        return SOURCE_REGISTRY[source_id].model_copy(deep=True)
    except KeyError as exc:
        raise ValueError(f"Unknown crawler source: {source_id}") from exc


def canonicalize_target(source: SourceDefinition, target: str) -> str:
    if not isinstance(target, str) or not target or len(target) > 2048:
        raise ValueError("Invalid crawl target")
    if re.search(r"[\x00-\x20\x7f]", target) or "\\" in target:
        raise SourcePolicyError("Control characters and backslashes are forbidden in targets")
    try:
        parts = urlsplit(target)
        port = parts.port
    except ValueError as exc:
        raise ValueError("Invalid crawl URL") from exc
    host = (parts.hostname or "").lower()
    if host not in source.allowed_domains or parts.username is not None or parts.password is not None:
        raise SourcePolicyError("Crawl target is outside the source allowlist")
    if parts.scheme != "https" and not (source.local_only and parts.scheme == "http"):
        raise SourcePolicyError("Source requires HTTPS")
    if not source.local_only and port not in (None, 443):
        raise SourcePolicyError("Public sources require the default HTTPS port")
    if source.local_only and host == "dynamic-lab" and (parts.scheme != "http" or port != 8080):
        raise SourcePolicyError("Container lab is restricted to http://dynamic-lab:8080")
    if source.source_id == "fundgz" and (not re.fullmatch(r"/js/[0-9]{6}\.js", parts.path) or parts.query or parts.fragment):
        raise SourcePolicyError("fundgz targets require the exact six-digit fund URL template")
    query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=False)
    if source.source_id == "index_quote":
        if target not in {f"https://qt.gtimg.cn/q={symbol}" for symbol in INDEX_QUOTE_SYMBOLS.values()}:
            raise SourcePolicyError("Index quotes require the exact reviewed Tencent single-symbol URL")
        return target
    if any(re.search(r"token|secret|password|authorization|cookie|api[_-]?key", key, re.I)
           for key, _ in query):
        raise SourcePolicyError("Credentials are forbidden in crawl URLs")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and not (parts.scheme == "https" and port == 443 or parts.scheme == "http" and port == 80):
        netloc += f":{port}"
    canonical = urlunsplit((parts.scheme, netloc, quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~"), urlencode(sorted(query)), ""))
    if len(canonical.encode("ascii")) > 2048:
        raise SourcePolicyError("Canonical target exceeds the storage/index budget")
    return canonical
