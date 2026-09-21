"""Pure source adapters and a bounded HTTP transport; no JavaScript execution."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import httpx

from app.crawler.contracts import ErrorCategory, SourceDefinition
from app.crawler.errors import CrawlError
from app.crawler.registry import INDEX_QUOTE_SYMBOLS, canonicalize_target, get_source


@dataclass(frozen=True)
class HttpFetchResult:
    status_code: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)
    url: str | None = None


class Fetcher(Protocol):
    async def fetch(self, source: SourceDefinition, target: str) -> HttpFetchResult: ...


class SourceAdapter(Protocol):
    source_id: str
    parser_version: str
    schema_version: str

    def build_target(self, target: str) -> str: ...
    def parse(self, body: bytes) -> list[dict[str, Any]]: ...
    def normalize(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]: ...


class TargetBindingValidator(Protocol):
    """Optional adapter capability, evaluated per observation after cached parsing."""

    def validate_target(self, records: list[dict[str, Any]], canonical_target: str) -> None: ...


class ResponseBindingValidator(Protocol):
    """Bind even empty disclosures using identity in the immutable response."""

    def validate_response(self, body: bytes, canonical_target: str) -> None: ...


class HttpFetcher:
    """Injected clients support offline MockTransport. Redirects are never followed."""

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client

    async def fetch(self, source: SourceDefinition, target: str) -> HttpFetchResult:
        target = canonicalize_target(source, target)
        if self.client is not None:
            return await self._request(self.client, source, target)
        # Environment proxy settings cannot change an approved source's route.
        async with httpx.AsyncClient(trust_env=False) as client:
            return await self._request(client, source, target)

    @staticmethod
    async def _request(client: httpx.AsyncClient, source: SourceDefinition, target: str) -> HttpFetchResult:
        # Revalidate even a caller-mutated nested dictionary before any request.
        policy = SourceDefinition.model_validate(source.model_dump())
        headers = {"user-agent": "FundDashboardCrawler/1.0", **policy.request_headers}
        # A bare Request deliberately does not inherit client cookies, auth, or
        # default headers; those are unrelated to this public source's policy.
        request = httpx.Request("GET", target, headers=headers,
                                extensions={"timeout": httpx.Timeout(source.timeout_seconds).as_dict()})
        response = await client.send(request, stream=True, follow_redirects=False, auth=None)
        try:
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > source.max_body_bytes:
                    raise CrawlError(ErrorCategory.POLICY, "Response exceeds configured size limit", blocked=True)
                chunks.append(chunk)
            return HttpFetchResult(response.status_code, b"".join(chunks), dict(response.headers), str(response.url))
        finally:
            await response.aclose()


def _literal(text: str, pattern: str, delimiters: str = ";") -> Any:
    match = re.search(pattern, text)
    if not match:
        raise ValueError("Missing expected JSON literal")
    raw = text[match.end():].lstrip()
    value, end = json.JSONDecoder(parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON"))).raw_decode(raw)
    tail = raw[end:].lstrip()
    if tail and tail[0] not in delimiters:
        raise ValueError("Unexpected expression after JSON literal")
    return value


def _number(value: Any, optional: bool = False) -> float | None:
    if value is None or isinstance(value, str) and value.strip() in ("", "--", "---", "—"):
        if optional:
            return None
        raise ValueError("Required number is missing")
    if isinstance(value, bool):
        raise ValueError("Boolean is not a number")
    result = float(str(value).strip().replace(",", "").replace("，", "").removesuffix("%"))
    if not math.isfinite(result):
        raise ValueError("Number must be finite")
    return result


def _nav_date(value: Any) -> str:
    number = _number(value)
    if number is None or number <= 0:
        raise ValueError("Invalid NAV timestamp")
    return datetime.fromtimestamp(number / 1000, timezone(timedelta(hours=8))).date().isoformat()


class EastmoneyAdapter:
    def __init__(self, source_id: str):
        source = get_source(source_id)
        if source_id not in ("fund_catalog", "fund_nav", "fund_holdings", "tracking_index"):
            raise ValueError("Eastmoney adapter requires a public source")
        self.source_id = source_id
        self.parser_version, self.schema_version = source.parser_version, source.schema_version

    def build_target(self, target: str) -> str:
        if target.startswith(("https://", "http://")):
            return canonicalize_target(get_source(self.source_id), target)
        if self.source_id == "fund_catalog":
            if target not in ("catalog", "all"):
                raise ValueError("Catalog target must be catalog or all")
            return "https://fund.eastmoney.com/js/fundcode_search.js"
        if self.source_id == "fund_holdings":
            match = re.fullmatch(r"([0-9]{6})/([0-9]{4})", target)
            if not match:
                raise ValueError("Holdings target must be fund_code/year")
            return "https://fundf10.eastmoney.com/FundArchivesDatas.aspx?" + urlencode({
                "type": "jjcc", "code": match[1], "topline": "10000", "year": match[2], "month": "",
            })
        if not re.fullmatch(r"[0-9]{6}", target):
            raise ValueError("Fund target must contain six digits")
        if self.source_id == "fund_nav":
            return f"https://fund.eastmoney.com/pingzhongdata/{target}.js"
        return f"https://fundf10.eastmoney.com/jbgk_{target}.html"

    def validate_response(self, body: bytes, canonical_target: str) -> None:
        if self.source_id == "fund_catalog":
            return
        target = urlsplit(canonicalize_target(get_source(self.source_id), canonical_target))
        text = body.decode("utf-8-sig", errors="strict")
        if self.source_id == "fund_nav":
            match = re.fullmatch(r"/pingzhongdata/([0-9]{6})\.js", target.path)
            if match is None or target.query:
                raise ValueError("Invalid NAV target identity")
            expected = match[1]
            pattern = r"\bvar\s+fS_code\s*=\s*"
            if len(re.findall(pattern, text)) != 1:
                raise ValueError("Missing or ambiguous NAV response identity")
            codes = [_literal(text, pattern)]
        elif self.source_id == "tracking_index":
            match = re.fullmatch(r"/jbgk_([0-9]{6})\.html", target.path)
            if match is None or target.query:
                raise ValueError("Invalid tracking target identity")
            expected = match[1]
            titles = BeautifulSoup(text, "html.parser").find_all("title")
            if len(titles) != 1:
                raise ValueError("Missing or ambiguous tracking title")
            codes = re.findall(r"(?<![0-9])[0-9]{6}(?![0-9])", titles[0].get_text())
        else:
            query = parse_qs(target.query, keep_blank_values=True)
            codes_in_target = query.get("code", [])
            years_in_target = query.get("year", [])
            if (target.path != "/FundArchivesDatas.aspx" or len(codes_in_target) != 1
                    or len(years_in_target) != 1 or not re.fullmatch(r"[0-9]{4}", years_in_target[0])):
                raise ValueError("Invalid holdings target identity")
            expected = codes_in_target[0]
            expected_year = years_in_target[0]
            content = _literal(text, r'''(?:\bcontent|["']content["'])\s*:\s*''', ",}")
            if not isinstance(content, str):
                raise ValueError("Holdings content must be HTML")
            response_year = _literal(text, r'''(?:\bcuryear|["']curyear["'])\s*:\s*''', ",}")
            if (isinstance(response_year, bool) or not isinstance(response_year, (int, str))
                    or str(response_year) != expected_year):
                raise ValueError("Holdings response year does not match requested year")
            codes = []
            for link in BeautifulSoup(content, "html.parser").find_all("a", href=True):
                match = re.fullmatch(r"(?:https?:)?//fund\.eastmoney\.com/([0-9]{6})\.html", link["href"])
                if match:
                    codes.append(match[1])
        if (not codes or any(not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code)
                             or code != expected for code in codes)):
            raise ValueError("Fund response identity does not match requested code")

    def validate_target(self, records: list[dict[str, Any]], canonical_target: str) -> None:
        if self.source_id != "fund_holdings" or not records:
            return
        target = urlsplit(canonicalize_target(get_source(self.source_id), canonical_target))
        years = parse_qs(target.query, keep_blank_values=True).get("year", [])
        if len(years) != 1 or not re.fullmatch(r"[0-9]{4}", years[0]):
            raise ValueError("Invalid holdings target year")
        if any(not isinstance(row.get("quarter"), str)
               or not re.fullmatch(rf"{re.escape(years[0])}Q[1-4]", row["quarter"])
               for row in records):
            raise ValueError("Holdings disclosure quarter does not match requested year")

    def parse(self, body: bytes) -> list[dict[str, Any]]:
        text = body.decode("utf-8-sig", errors="strict")
        if self.source_id == "fund_catalog":
            value = _literal(text, r"\bvar\s+[\w$]+\s*=\s*")
            if not isinstance(value, list):
                raise ValueError("Catalog must be a list")
            records = []
            for row in value:
                if not isinstance(row, list) or len(row) < 4 or not isinstance(row[0], str) or not re.fullmatch(r"[0-9]{6}", row[0]):
                    raise ValueError("Invalid catalog row")
                if not isinstance(row[2], str) or not row[2].strip() or row[3] is not None and not isinstance(row[3], str):
                    raise ValueError("Invalid catalog name or type")
                records.append({"code": row[0], "name": row[2], "fund_type": row[3] or None})
            return records
        if self.source_id == "fund_nav":
            unit = _literal(text, r"\bData_netWorthTrend\s*=\s*")
            cumulative = _literal(text, r"\bData_ACWorthTrend\s*=\s*")
            if not isinstance(unit, list) or not isinstance(cumulative, list):
                raise ValueError("NAV series must be lists")
            by_date = {}
            for row in cumulative:
                if not isinstance(row, list) or len(row) != 2:
                    raise ValueError("Invalid cumulative NAV row")
                date = _nav_date(row[0])
                if date in by_date:
                    raise ValueError("Duplicate cumulative NAV date")
                value = _number(row[1], optional=True)
                if value is not None and value <= 0:
                    raise ValueError("Invalid cumulative NAV")
                by_date[date] = value
            if any(not isinstance(row, dict) for row in unit):
                raise ValueError("Invalid unit NAV row")
            return [{"date": _nav_date(row["x"]), "unit_nav": _number(row["y"]),
                     "cumulative_nav": by_date.get(_nav_date(row["x"])),
                     "daily_change_pct": _number(row.get("equityReturn"), optional=True)} for row in unit]
        if self.source_id == "fund_holdings":
            return self._holdings(text)
        soup = BeautifulSoup(text, "html.parser")
        label = next((cell for cell in soup.select("th, td") if cell.get_text(strip=True) == "跟踪标的"), None)
        if label is None or label.find_next_sibling("td") is None:
            raise ValueError("Missing tracking-index metadata")
        name = label.find_next_sibling("td").get_text(strip=True)
        if name in ("", "--", "无跟踪标的", "该基金无跟踪标的"):
            return []
        # Preserve disclosure verbatim: do not guess an unprovided exchange secid.
        return [{"tracking_index_name": name}]

    @staticmethod
    def _holdings(text: str) -> list[dict[str, Any]]:
        if text.find("{") < 0 or text.rfind("}") <= text.find("{"):
            raise ValueError("Invalid holdings wrapper")
        content = _literal(text, r'''(?:\bcontent|["']content["'])\s*:\s*''', ",}")
        if not isinstance(content, str):
            raise ValueError("Holdings content must be HTML")
        soup = BeautifulSoup(content, "html.parser")
        if not content.strip() or not soup.find("table") and re.search(r"暂无(?:相关)?数据|没有相关数据", soup.get_text()):
            return []
        quarters = []
        for heading in soup.find_all("h4"):
            match = re.search(r"(\d{4})\s*年\s*([1-4])\s*季度", heading.get_text())
            if match:
                quarters.append(((int(match[1]), int(match[2])), heading))
        if not quarters:
            raise ValueError("Missing holdings quarter")
        (year, quarter), heading = max(quarters, key=lambda item: item[0])
        table = heading.find_next(["h4", "table"])
        if table is None or table.name != "table":
            raise ValueError("missing latest-quarter table")
        columns = {re.sub(r"[（(].*?[）)]", "", re.sub(r"\s+", "", cell.get_text())): index
                   for index, cell in enumerate(table.find_all("th"))}
        if not {"股票代码", "股票名称", "占净值比例"}.issubset(columns):
            raise ValueError("Missing holdings columns")
        records = []
        for row in table.find_all("tr"):
            cells = [cell.get_text("", strip=True) for cell in row.find_all("td", recursive=False)]
            if not cells:
                continue
            if len(cells) != len(columns):
                raise ValueError("Invalid holdings row width")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]*", cells[columns["股票代码"]]):
                raise ValueError("Invalid holding security code")
            def number(column):
                return _number(cells[columns[column]], optional=True) if column in columns else None
            records.append({"quarter": f"{year}Q{quarter}", "stock_code": cells[columns["股票代码"]],
                            "stock_name": cells[columns["股票名称"]],
                            "weight_pct": _number(cells[columns["占净值比例"]]),
                            "shares_held": number("持股数"), "market_value": number("持仓市值")})
        if not records:
            raise ValueError("Empty holdings table without an explicit no-data response")
        return records

    def normalize(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return normalize_records(records)


def validate_static_fund_records(source_id: str, records: list[dict[str, Any]]) -> None:
    """Legacy readers require shape/range/uniqueness, but intentionally read history.

    Reuse the crawler's rules without applying present-day freshness to historical
    service calls. The crawler pipeline still evaluates full capture-time quality.
    """
    from app.crawler.quality import evaluate_quality
    source = get_source(source_id)
    source.quality.freshness_field = None
    source.quality.max_age_seconds = None
    if source_id == "fund_nav":
        source.quality.allow_empty = True
    report = evaluate_quality(records, source, "0" * 64, datetime(2000, 1, 1, tzinfo=timezone.utc),
                              source.parser_version, source.schema_version)
    if report.issues:
        raise ValueError("; ".join(sorted({issue.message for issue in report.issues})))


class IndexQuoteAdapter:
    source_id = "index_quote"
    parser_version = "index_quote.v2"
    schema_version = "index_quote.v2"

    def build_target(self, target: str) -> str:
        if target in INDEX_QUOTE_SYMBOLS:
            target = f"https://qt.gtimg.cn/q={INDEX_QUOTE_SYMBOLS[target]}"
        return canonicalize_target(get_source(self.source_id), target)

    def parse(self, body: bytes) -> list[dict[str, Any]]:
        text = body.decode("gbk").strip()
        match = re.fullmatch(r'v_((?:sh|sz)[0-9]{6})="([^"\r\n]*)";', text)
        if match is None or match[1] not in INDEX_QUOTE_SYMBOLS.values():
            raise ValueError("Expected exactly one reviewed Tencent full-quote assignment")
        symbol, data = match[1], match[2].split("~")
        if len(data) < 33:
            raise ValueError("Tencent full quote is truncated")
        code, name = data[2], data[1]
        if not re.fullmatch(r"[0-9]{6}", code) or code != symbol[2:] or not name.strip():
            raise ValueError("Invalid index quote identity")
        latest = FundgzAdapter._number(data[3], positive=True)
        previous = FundgzAdapter._number(data[4], positive=True)
        change = FundgzAdapter._number(data[32])
        derived = (latest / previous - 1) * 100
        difference = abs(change - derived)
        if (change <= -100 or not math.isfinite(derived)
                or difference > 0.02 and not math.isclose(difference, 0.02, rel_tol=0, abs_tol=1e-12)):
            raise ValueError("Index quote percentage disagrees with the raw price ratio")
        stamp = data[30]
        if not re.fullmatch(r"[0-9]{14}", stamp):
            raise ValueError("Index quote timestamp must use YYYYMMDDHHMMSS")
        as_of = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone(timedelta(hours=8)))
        return [{"code": code, "symbol": symbol, "name": name, "raw_latest": latest, "raw_previous": previous,
                 "change_pct": change, "as_of": as_of.isoformat()}]

    def normalize(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return normalize_records(records)

    def validate_target(self, records: list[dict[str, Any]], canonical_target: str) -> None:
        target = canonicalize_target(get_source(self.source_id), canonical_target)
        expected = target.rsplit("=", 1)[1]
        if len(records) != 1 or records[0].get("symbol") != expected or records[0].get("code") != expected[2:]:
            raise ValueError("Index response identity does not match requested symbol")


class FundgzAdapter:
    source_id = "fundgz"
    parser_version = "fundgz.v1"
    schema_version = "fundgz.v1"

    def build_target(self, target: str) -> str:
        if isinstance(target, str) and re.fullmatch(r"[0-9]{6}", target):
            target = f"https://fundgz.1234567.com.cn/js/{target}.js"
        return canonicalize_target(get_source(self.source_id), target)

    @staticmethod
    def _number(value: Any, *, positive: bool = False) -> float:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError("Invalid estimate number")
        raw = str(value).strip()
        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", raw):
            raise ValueError("Invalid estimate number")
        number = float(raw)
        if not math.isfinite(number) or positive and number <= 0:
            raise ValueError("Estimate numbers must be finite and NAV must be positive")
        return number

    def parse(self, body: bytes) -> list[dict[str, Any]]:
        text = body.decode("utf-8-sig").strip()
        match = re.fullmatch(r"jsonpgz\s*\(\s*(\{.*\})\s*\)\s*;", text, re.S)
        if match is None:
            raise ValueError("Expected one jsonpgz JSON object callback")
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON member")
                result[key] = value
            return result
        value = json.loads(match[1], object_pairs_hook=unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
        code, name = value.get("fundcode"), value.get("name")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("Estimate fund code must contain six digits")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Estimate fund name is missing")
        published, as_of = value.get("jzrq"), value.get("gztime")
        if not isinstance(published, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", published):
            raise ValueError("Invalid published NAV date")
        published_date = date.fromisoformat(published)
        if not isinstance(as_of, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(?::[0-9]{2})?", as_of):
            raise ValueError("Invalid estimate timestamp")
        stamp = datetime.strptime(as_of, "%Y-%m-%d %H:%M:%S" if len(as_of) == 19 else "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=8)))
        if published_date > stamp.date():
            raise ValueError("Published NAV date is after estimate date")
        change = self._number(value.get("gszzl"))
        if change < -100:
            raise ValueError("Estimate change cannot be below minus 100 percent")
        return [{"code": code, "name": name, "published_nav": self._number(value.get("dwjz"), positive=True),
                 "published_date": published_date.isoformat(), "estimated_nav": self._number(value.get("gsz"), positive=True),
                 "estimated_change_pct": change, "as_of": stamp.isoformat()}]

    def normalize(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return normalize_records(records)

    def validate_target(self, records: list[dict[str, Any]], canonical_target: str) -> None:
        canonical = canonicalize_target(get_source(self.source_id), canonical_target)
        expected = canonical.rsplit("/", 1)[1].removesuffix(".js")
        if not records or any(row.get("code") != expected for row in records):
            raise ValueError("Response fund identity does not match the requested code")


def normalize_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise ValueError("Parser output must be a list of objects")
    # JSON round-trip enforces portable finite data and stable order, without eval.
    return sorted((json.loads(json.dumps(row, allow_nan=False, sort_keys=True)) for row in records),
                  key=lambda row: json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


class LocalDynamicAdapter:
    source_id = "local_dynamic_lab"
    parser_version = "local_dynamic_lab.v1"
    schema_version = "local_dynamic_lab.v1"

    def build_target(self, target: str) -> str:
        return canonicalize_target(get_source(self.source_id), target)

    def parse(self, body: bytes) -> list[dict[str, Any]]:
        text = body.decode("utf-8-sig")
        if text.lstrip().startswith("<"):
            soup = BeautifulSoup(text, "html.parser")
            payload = soup.select_one('script#crawler-data[type="application/json"]')
            if payload is None:
                quote = soup.select_one('[data-test="quote-card"]')
                if quote is None or quote.select_one('[data-field="price"]') is None:
                    raise ValueError("Dynamic snapshot is missing rendered quote data")
                records = [{"id": "quote", "price": _number(quote.select_one('[data-field="price"]').get_text()),
                            "selector_id": quote.get("id")}]
                records += [{"id": f"lazy-{i}", "text": row.get_text(strip=True)}
                            for i, row in enumerate(soup.select('[data-test="lazy-record"]'))]
                records += [{"id": f"frame-{i}", "value": _number(row.select_one('[data-field="value"]').get_text(types=None))}
                            for i, row in enumerate(soup.select('template[data-crawler-frame] [data-test="iframe-record"]'))]
                if len(records) < 4:
                    raise ValueError("Dynamic snapshot is missing delayed or iframe records")
                return records
            text = payload.get_text()
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("records")
        if not isinstance(data, list):
            raise ValueError("Local lab payload must contain a records list")
        return data

    def normalize(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return normalize_records(records)


def default_adapters() -> dict[tuple[str, str, str], SourceAdapter]:
    adapters = [EastmoneyAdapter(name) for name in ("fund_catalog", "fund_nav", "fund_holdings", "tracking_index")]
    adapters.append(LocalDynamicAdapter())
    adapters.append(FundgzAdapter())
    adapters.append(IndexQuoteAdapter())
    return {(a.source_id, a.parser_version, a.schema_version): a for a in adapters}
