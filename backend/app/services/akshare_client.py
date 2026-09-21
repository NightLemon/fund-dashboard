import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import akshare as ak
import requests as _requests
from app.crawler.adapters import EastmoneyAdapter, validate_static_fund_records

logger = logging.getLogger(__name__)

# Do not retry parsing errors, HTTP status errors, or arbitrary OSErrors.
_RETRYABLE = (
    ConnectionError, TimeoutError,
    _requests.exceptions.ConnectionError,
    _requests.exceptions.Timeout,
    _requests.exceptions.ChunkedEncodingError,
)
_REQUEST_TIMEOUT = 12
_FUND_HEADERS = {"Referer": "https://fundf10.eastmoney.com/"}
_CHINA_TZ = timezone(timedelta(hours=8))


class DataSourceError(RuntimeError):
    """An upstream request or payload failed, rather than a valid empty dataset."""

    def __init__(self, source: str, detail: str):
        self.source = source
        super().__init__(f"{source}: {detail}")


def _retry(max_attempts: int = 2, delay: float = 0.25):
    """Bounded transport retries; apply only to requests with their own timeout."""
    if not 1 <= max_attempts <= 3 or not math.isfinite(delay) or not 0 <= delay <= 1:
        raise ValueError("retry budget must be 1..3 attempts and 0..1 seconds delay")

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            for attempt in range(max_attempts):
                try:
                    return func(*args, **kwargs)
                except _RETRYABLE as e:
                    if attempt < max_attempts - 1:
                        logger.warning("%s attempt %d failed: %s, retrying...",
                                       func.__name__, attempt + 1, e)
                        time.sleep(delay * (attempt + 1))
                    else:
                        raise
        return wrapper
    return decorator


@_retry()
def _request(url: str, *, headers: dict, params: dict | None):
    return _requests.get(url, headers=headers, params=params, timeout=_REQUEST_TIMEOUT)


def _get_text(url: str, source: str, *, headers: dict | None = None,
              params: dict | None = None, encoding: str | None = None) -> str:
    try:
        response = _request(url, headers=headers or _FUND_HEADERS, params=params)
        response.raise_for_status()
        if not 200 <= response.status_code < 300:
            raise DataSourceError(source, f"HTTP {response.status_code}")
        if encoding:
            response.encoding = encoding
        return response.text
    except (_requests.exceptions.RequestException, ConnectionError, TimeoutError) as exc:
        raise DataSourceError(source, str(exc)) from exc


def _shared_fund_rows(source_id: str, text: str, error_source: str):
    """One pure parser/normalizer for the crawler and legacy dataclass readers."""
    try:
        adapter = EastmoneyAdapter(source_id)
        parsed = adapter.parse(text.encode("utf-8"))
        rows = adapter.normalize(parsed)
        validate_static_fund_records(source_id, rows)
        # Keep the legacy source ordering while consuming normalized row values.
        keys = {"fund_catalog": ("code",), "fund_nav": ("date",),
                "fund_holdings": ("quarter", "stock_code"), "tracking_index": ("tracking_index_name",)}[source_id]
        order = {tuple(row[key] for key in keys): index for index, row in enumerate(parsed)}
        return sorted(rows, key=lambda row: order[tuple(row[key] for key in keys)])
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, OSError) as exc:
        raise DataSourceError(error_source, str(exc)) from exc


def _number(value, *, optional: bool = False) -> float | None:
    if value is None or (isinstance(value, str) and value.strip() in ("", "--", "---", "—")):
        if optional:
            return None
        raise ValueError("missing number")
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    cleaned = str(value).strip().replace(",", "").replace("，", "").removesuffix("%")
    number = float(cleaned)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def _quote_time(value: str, provider: str, symbol: str) -> datetime:
    """Parse source time as China-local naive; freshness belongs to the price layer."""
    is_us = provider == "tencent" and symbol.startswith("us")
    if provider == "sina" or is_us:
        pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}"
        date_format = "%Y-%m-%d %H:%M:%S"
    elif symbol.startswith("hk"):
        pattern = r"[0-9]{4}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}"
        date_format = "%Y/%m/%d %H:%M:%S"
    else:
        pattern = r"[0-9]{14}"
        date_format = "%Y%m%d%H%M%S"
    if not re.fullmatch(pattern, value):
        raise ValueError("invalid quote timestamp format")
    # strptime validates Gregorian dates and clock ranges, not just field width.
    parsed = datetime.strptime(value, date_format)
    source_tz = ZoneInfo("America/New_York") if is_us else _CHINA_TZ
    local = parsed.replace(tzinfo=source_tz)
    if is_us and local.utcoffset() != local.replace(fold=1).utcoffset():
        # Without an offset, DST gaps/folds cannot identify a unique instant.
        raise ValueError("ambiguous or nonexistent US quote time")
    return local.astimezone(_CHINA_TZ).replace(tzinfo=None)


def _fund_code(symbol: str):
    if not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}", symbol):
        raise ValueError("fund code must contain six digits")


@dataclass
class HoldingRecord:
    stock_code: str
    stock_name: str
    weight_pct: float
    shares_held: float | None
    market_value: float | None
    quarter: str


@dataclass
class NAVRecord:
    date: str
    unit_nav: float
    cumulative_nav: float | None = None
    daily_change_pct: float | None = None


@dataclass
class StockPrice:
    code: str
    name: str
    price: float
    prev_close: float
    change_pct: float
    quote_time: datetime | None = None  # Source time, China-local naive; never receive time.


@dataclass
class FundBasicInfo:
    code: str
    name: str
    fund_type: str | None = None


@dataclass
class IndexInfo:
    name: str           # e.g. "沪深300指数"
    index_code: str     # e.g. "000300"
    secid: str          # e.g. "1.000300" for Eastmoney API


# Common index name -> Eastmoney secid mapping
INDEX_NAME_TO_SECID: dict[str, IndexInfo] = {
    "沪深300": IndexInfo("沪深300", "000300", "1.000300"),
    "沪深300指数": IndexInfo("沪深300", "000300", "1.000300"),
    "中证500": IndexInfo("中证500", "000905", "1.000905"),
    "中证500指数": IndexInfo("中证500", "000905", "1.000905"),
    "中证1000": IndexInfo("中证1000", "000852", "1.000852"),
    "中证1000指数": IndexInfo("中证1000", "000852", "1.000852"),
    "上证50": IndexInfo("上证50", "000016", "1.000016"),
    "上证50指数": IndexInfo("上证50", "000016", "1.000016"),
    "创业板指": IndexInfo("创业板指", "399006", "0.399006"),
    "创业板指数": IndexInfo("创业板指", "399006", "0.399006"),
    "科创50": IndexInfo("科创50", "000688", "1.000688"),
    "科创50指数": IndexInfo("科创50", "000688", "1.000688"),
    "中证100": IndexInfo("中证100", "000903", "1.000903"),
    "中证100指数": IndexInfo("中证100", "000903", "1.000903"),
    "中证800": IndexInfo("中证800", "000906", "1.000906"),
    "中证800指数": IndexInfo("中证800", "000906", "1.000906"),
    "中证红利": IndexInfo("中证红利", "000922", "1.000922"),
    "中证红利指数": IndexInfo("中证红利", "000922", "1.000922"),
    "中证A500": IndexInfo("中证A500", "000510", "1.000510"),
    "中证A500指数": IndexInfo("中证A500", "000510", "1.000510"),
    "深证成指": IndexInfo("深证成指", "399001", "0.399001"),
    "上证指数": IndexInfo("上证指数", "000001", "1.000001"),
    "恒生指数": IndexInfo("恒生指数", "HSI", "100.HSI"),
    "恒生科技指数": IndexInfo("恒生科技", "HSTECH", "100.HSTECH"),
    "纳斯达克100": IndexInfo("纳斯达克100", "NDX", "100.NDX"),
    "标普500": IndexInfo("标普500", "SPX", "100.SPX"),
    "中证白酒": IndexInfo("中证白酒", "399997", "0.399997"),
    "中证白酒指数": IndexInfo("中证白酒", "399997", "0.399997"),
    "中证新能源": IndexInfo("中证新能源", "399808", "0.399808"),
    "中证新能源指数": IndexInfo("中证新能源", "399808", "0.399808"),
    "中证医药": IndexInfo("中证医药", "399933", "0.399933"),
    "中证医药指数": IndexInfo("中证医药", "399933", "0.399933"),
    "中证消费": IndexInfo("中证消费", "000932", "1.000932"),
    "中证消费指数": IndexInfo("中证消费", "000932", "1.000932"),
    "中证银行": IndexInfo("中证银行", "399986", "0.399986"),
    "中证银行指数": IndexInfo("中证银行", "399986", "0.399986"),
    "中证军工": IndexInfo("中证军工", "399967", "0.399967"),
    "中证军工指数": IndexInfo("中证军工", "399967", "0.399967"),
    "中证半导体": IndexInfo("中证半导体", "990001", "0.990001"),
    "国证芯片": IndexInfo("国证芯片", "980017", "0.980017"),
    "中证全指半导体": IndexInfo("中证全指半导体", "H30184", "0.H30184"),
    "恒生中国企业指数": IndexInfo("恒生国企", "HSCEI", "100.HSCEI"),
    "中证港股通50": IndexInfo("中证港股通50", "930931", "1.930931"),
}


@dataclass
class IndexPrice:
    secid: str
    name: str
    change_pct: float
    quote_time: datetime | None = None  # Same time contract as StockPrice.


class AkshareClient:
    """Fund payload parsers are shared with crawler adapters.

    Legacy network behavior/dataclasses remain compatible. Sina/Tencent quote
    parsing and the unused full-market AkShare call are not crawler evidence.
    """

    def fetch_fund_holdings(self, symbol: str, year: str) -> list[HoldingRecord]:
        _fund_code(symbol)
        if not re.fullmatch(r"[0-9]{4}", year):
            raise ValueError("year must contain four digits")
        source = f"holdings/{symbol}/{year}"
        text = _get_text(
            "https://fundf10.eastmoney.com/FundArchivesDatas.aspx", source,
            params={"type": "jjcc", "code": symbol, "topline": "10000",
                    "year": year, "month": "", "rt": str(time.time())},
        )
        rows = _shared_fund_rows("fund_holdings", text, source)
        if any(row["quarter"][:4] != year for row in rows):
            raise DataSourceError(source, "unexpected report year")
        return [HoldingRecord(**{**row, "quarter": f"{row['quarter'][:4]}年{row['quarter'][-1]}季度"}) for row in rows]

    def fetch_fund_nav_history(self, symbol: str) -> list[NAVRecord]:
        _fund_code(symbol)
        source = f"nav/{symbol}"
        text = _get_text(f"https://fund.eastmoney.com/pingzhongdata/{symbol}.js", source)
        rows = _shared_fund_rows("fund_nav", text, source)
        return sorted([NAVRecord(**row) for row in rows], key=lambda record: record.date)

    def fetch_stock_prices_batch(self, stock_codes: set[str]) -> dict[str, StockPrice]:
        """Sina for SH/SZ, Tencent for missing/error batches and BJ/HK stocks."""
        routing = {}
        for code in sorted(stock_codes):
            remote = self._stock_symbol(code)
            if remote:
                routing[code] = remote
            else:
                logger.warning("Unsupported stock symbol: %s", code)
        if not routing:
            return {}

        quotes = {}
        sina_symbols = {symbol for symbol in routing.values() if symbol.startswith(("sh", "sz"))}
        if sina_symbols:
            try:
                quotes.update(self._fetch_quote_batches(sina_symbols, "sina"))
            except DataSourceError as exc:
                logger.warning("Sina failed; falling back to Tencent: %s", exc)
        missing = set(routing.values()) - quotes.keys()
        if missing:
            try:
                quotes.update(self._fetch_quote_batches(missing, "tencent"))
            except DataSourceError:
                if not quotes:
                    raise
                logger.warning("Tencent failed; keeping available Sina quotes", exc_info=True)
        return {
            code: StockPrice(code, quote.name, quote.price, quote.prev_close, quote.change_pct,
                             quote_time=quote.quote_time)
            for code, remote in routing.items() if (quote := quotes.get(remote)) is not None
        }

    @staticmethod
    def _stock_symbol(code: str) -> str | None:
        if not re.fullmatch(r"[0-9]{1,6}", code):
            return None
        if len(code) <= 5:
            return f"hk{code.zfill(5)}"
        # BJ's new 920xxx codes must be classified BEFORE Shanghai's 9-prefix.
        if code.startswith(("4", "8", "92")):
            return f"bj{code}"
        if code.startswith(("6", "9")):
            return f"sh{code}"
        if code.startswith(("0", "2", "3")):
            return f"sz{code}"
        return None

    def _fetch_quote_batches(self, symbols: set[str], provider: str) -> dict[str, StockPrice]:
        """Keep good batches, whitelist response symbols, reject unusable quotes."""
        result = {}
        ordered = sorted(symbols)
        if provider == "sina":
            url = "https://hq.sinajs.cn/?list="
            referer = "https://finance.sina.com.cn/"
            pattern = r'(?:var\s+)?hq_str_([\w.]+)\s*=\s*"([^"\r\n]*)"'
        else:
            url = "https://qt.gtimg.cn/q="
            referer = "https://finance.qq.com/"
            pattern = r'\bv_([\w.]+)\s*=\s*"([^"\r\n]*)"'
        for offset in range(0, len(ordered), 80):
            batch = ordered[offset:offset + 80]
            try:
                # Keep literal commas: URL-encoded commas break Sina batches.
                text = _get_text(url + ",".join(batch), provider,
                                 headers={"Referer": referer}, encoding="gbk")
            except DataSourceError as exc:
                logger.warning("%s batch %d failed: %s", provider, offset // 80, exc)
                continue
            for match in re.finditer(pattern, text):
                symbol, payload = match.groups()
                if symbol not in batch:
                    continue
                parts = payload.split("," if provider == "sina" else "~")
                try:
                    if provider == "sina":
                        if len(parts) < 32 or not parts[0].strip():
                            continue
                        quote_time = _quote_time(f"{parts[30]} {parts[31]}", provider, symbol)
                        name = parts[0]
                        price, prev = _number(parts[3]), _number(parts[2])
                        if prev <= 0 or price < 0:
                            continue
                        # Sina uses a zero last price before the opening quote.
                        price = price or prev
                        change = _number((price / prev - 1) * 100)
                    else:
                        # Full Tencent quotes share positions across A/BJ/HK/US.
                        # Do not parse s_* short quotes as full quotes.
                        if len(parts) < 33 or not parts[1].strip() or not parts[30].strip():
                            continue
                        if parts[2].lstrip(".") != symbol[2:]:
                            continue
                        quote_time = _quote_time(parts[30], provider, symbol)
                        name = parts[1]
                        price, prev = _number(parts[3]), _number(parts[4])
                        _number(parts[31])
                        change = _number(parts[32])
                        if price <= 0 or prev <= 0:
                            continue
                    result[symbol] = StockPrice(symbol[2:], name, price, prev, change,
                                                quote_time=quote_time)
                except ZoneInfoNotFoundError:
                    logger.warning("US quotes require America/New_York timezone data "
                                   "(install tzdata on Windows)")
                except (ValueError, TypeError, OverflowError):
                    continue
        missing = symbols - result.keys()
        if missing:
            logger.warning("%s quotes unavailable: %s", provider, ",".join(sorted(missing)))
        if symbols and not result:
            raise DataSourceError(provider, "no usable quotes for requested symbols")
        return result

    def fetch_all_stock_prices(self) -> dict[str, StockPrice]:
        """Legacy, unbounded AkShare full-market call; not used by normal refresh."""
        try:
            df = ak.stock_zh_a_spot_em()
            if df is None or df.empty:
                return {}

            result = {}
            for _, row in df.iterrows():
                code = str(row["代码"])
                try:
                    price = _number(row["最新价"])
                    prev_close = _number(row["昨收"])
                    change = _number(row["涨跌幅"])
                except (ValueError, TypeError):
                    continue
                if price <= 0 or prev_close <= 0:
                    continue
                result[code] = StockPrice(
                    code=code,
                    name=str(row["名称"]),
                    price=float(price),
                    prev_close=float(prev_close),
                    change_pct=change,
                )
            return result
        except Exception as e:
            raise DataSourceError("akshare/all_stock_prices", str(e)) from e

    def fetch_fund_tracking_index(self, symbol: str) -> IndexInfo | None:
        """Read the public metadata table without an unbounded AkShare request."""
        _fund_code(symbol)
        source = f"metadata/{symbol}"
        text = _get_text(f"https://fundf10.eastmoney.com/jbgk_{symbol}.html", source)
        rows = _shared_fund_rows("tracking_index", text, source)
        if not rows:
            return None
        tracking = rows[0]["tracking_index_name"]
        if tracking in INDEX_NAME_TO_SECID:
            return INDEX_NAME_TO_SECID[tracking]
        for name in sorted(INDEX_NAME_TO_SECID, key=len, reverse=True):
            if name in tracking:
                return INDEX_NAME_TO_SECID[name]
        logger.warning("Unknown tracking index for %s: %s", symbol, tracking)
        return None

    def detect_index_from_name(self, fund_name: str) -> IndexInfo | None:
        """Fallback: detect tracking index from fund name (e.g. '天弘沪深300ETF联接C')."""
        for name in sorted(INDEX_NAME_TO_SECID, key=len, reverse=True):
            # Skip generic names like "上证指数" that could match too broadly
            if len(name) >= 3 and name in fund_name:
                return INDEX_NAME_TO_SECID[name]
        return None

    def fetch_index_prices(self, secids: list[str]) -> dict[str, IndexPrice]:
        """Use full Tencent quotes, avoiding incompatible Sina global formats."""
        return self._fetch_index_prices_tencent(secids)

    def _fetch_index_prices_tencent(self, secids: list[str]) -> dict[str, IndexPrice]:
        international = {
            "100.HSI": "hkHSI", "100.HSTECH": "hkHSTECH",
            "100.HSCEI": "hkHSCEI", "100.NDX": "usNDX",
            # Probed usINX (.INX payload); usSPX has no quote.
            "100.SPX": "usINX",
        }
        routing = {}
        for secid in secids:
            if secid in international:
                routing[secid] = international[secid]
            elif re.fullmatch(r"[01]\.[A-Z0-9]{6}", secid):
                market, code = secid.split(".", 1)
                routing[secid] = ("sh" if market == "1" else "sz") + code
            else:
                logger.warning("Unsupported index secid: %s", secid)
        quotes = self._fetch_quote_batches(set(routing.values()), "tencent")
        return {
            secid: IndexPrice(secid, quote.name, quote.change_pct, quote_time=quote.quote_time)
            for secid, remote in routing.items() if (quote := quotes.get(remote)) is not None
        }

    def fetch_fund_list(self) -> list[FundBasicInfo]:
        source = "fund_catalog"
        text = _get_text("https://fund.eastmoney.com/js/fundcode_search.js", source)
        return [FundBasicInfo(**row) for row in _shared_fund_rows("fund_catalog", text, source)]


akshare_client = AkshareClient()
