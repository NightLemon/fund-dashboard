import logging
import time
from dataclasses import dataclass
from functools import wraps

import akshare as ak
import pandas as pd
import requests as _requests

logger = logging.getLogger(__name__)

# Exceptions that should trigger retry (network/SSL issues)
_RETRYABLE = (
    ConnectionError, TimeoutError, OSError,
    _requests.exceptions.RequestException,
)


def _retry(max_attempts: int = 3, delay: float = 2.0):
    """Retry decorator for akshare calls that may fail due to SSL/network errors."""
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


class AkshareClient:
    """Thin wrapper around akshare API calls."""

    @_retry()
    def fetch_fund_holdings(self, symbol: str, year: str) -> list[HoldingRecord]:
        try:
            df = ak.fund_portfolio_hold_em(symbol=symbol, date=year)
            if df is None or df.empty:
                return []

            # Get the latest quarter available
            quarters = df["季度"].unique()
            latest_quarter = quarters[0]
            latest = df[df["季度"] == latest_quarter]

            records = []
            for _, row in latest.iterrows():
                records.append(HoldingRecord(
                    stock_code=str(row["股票代码"]),
                    stock_name=str(row["股票名称"]),
                    weight_pct=float(row["占净值比例"]),
                    shares_held=float(row["持股数"]) if pd.notna(row.get("持股数")) else None,
                    market_value=float(row["持仓市值"]) if pd.notna(row.get("持仓市值")) else None,
                    quarter=str(latest_quarter),
                ))
            return records
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch holdings for %s: %s", symbol, e)
            return []

    @_retry()
    def fetch_fund_nav_history(self, symbol: str) -> list[NAVRecord]:
        try:
            df = ak.fund_open_fund_info_em(symbol=symbol, indicator="单位净值走势")
            if df is None or df.empty:
                return []

            records = []
            for _, row in df.iterrows():
                records.append(NAVRecord(
                    date=str(row["净值日期"]),
                    unit_nav=float(row["单位净值"]),
                    daily_change_pct=float(row["日增长率"]) if pd.notna(row.get("日增长率")) else None,
                ))
            return records
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch NAV history for %s: %s", symbol, e)
            return []

    @_retry()
    def fetch_stock_prices_batch(self, stock_codes: set[str]) -> dict[str, StockPrice]:
        """Fetch prices for specific stocks using Sina batch API (fast, <1s)."""
        if not stock_codes:
            return {}
        try:
            # Sina format: sh600519 (60xxxx/68xxxx/9xxxxx), sz000001 (00xxxx/30xxxx)
            # HK stocks (5 digits or less) not supported by sina the same way - skip them
            sina_codes = []
            for code in stock_codes:
                if len(code) <= 5:
                    continue  # Skip HK stocks for now
                if code.startswith("6") or code.startswith("9"):
                    sina_codes.append(f"sh{code}")
                else:
                    sina_codes.append(f"sz{code}")

            result = {}
            # Batch in groups of 80 to keep URL length reasonable
            for i in range(0, len(sina_codes), 80):
                batch = sina_codes[i:i+80]
                # Don't use params= because requests will URL-encode the comma,
                # which Sina rejects. Build the URL manually.
                url = "https://hq.sinajs.cn/?list=" + ",".join(batch)
                resp = _requests.get(
                    url,
                    timeout=10,
                    headers={"Referer": "https://finance.sina.com.cn/"},
                )
                resp.encoding = "gbk"
                for line in resp.text.splitlines():
                    # Format: var hq_str_sh600519="名称,今开,昨收,最新价,最高,最低,..."
                    if "=" not in line or '"' not in line:
                        continue
                    var_name, _, payload = line.partition("=")
                    sina_code = var_name.replace("var hq_str_", "").strip()
                    # Strip wrapping quotes and trailing ;
                    payload = payload.strip().rstrip(";").strip('"')
                    parts = payload.split(",")
                    if len(parts) < 4 or not parts[0]:
                        continue
                    # sh/sz prefix → original code
                    code = sina_code[2:]
                    try:
                        prev_close = float(parts[2])
                        price = float(parts[3])
                    except (ValueError, IndexError):
                        continue
                    if prev_close <= 0:
                        continue
                    # If market hasn't opened yet, price may be 0 - use prev_close
                    if price <= 0:
                        price = prev_close
                    change_pct = (price - prev_close) / prev_close * 100
                    result[code] = StockPrice(
                        code=code,
                        name=parts[0],
                        price=price,
                        prev_close=prev_close,
                        change_pct=change_pct,
                    )
            return result
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch stock prices: %s", e)
            return {}

    @_retry()
    def fetch_all_stock_prices(self) -> dict[str, StockPrice]:
        """Fallback: fetch ALL A-share stocks. Very slow (~3min), prefer fetch_stock_prices_batch."""
        try:
            df = ak.stock_zh_a_spot_em()
            if df is None or df.empty:
                return {}

            result = {}
            for _, row in df.iterrows():
                code = str(row["代码"])
                price = row["最新价"]
                prev_close = row["昨收"]
                if pd.isna(price) or pd.isna(prev_close) or prev_close == 0:
                    continue
                result[code] = StockPrice(
                    code=code,
                    name=str(row["名称"]),
                    price=float(price),
                    prev_close=float(prev_close),
                    change_pct=float(row["涨跌幅"]) if pd.notna(row["涨跌幅"]) else 0.0,
                )
            return result
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch stock prices: %s", e)
            return {}

    @_retry()
    def fetch_fund_tracking_index(self, symbol: str) -> IndexInfo | None:
        """Detect if a fund is an index/ETF feeder fund and return tracking index info."""
        try:
            df = ak.fund_overview_em(symbol=symbol)
            if df is None or df.empty:
                return None

            tracking = df.iloc[0].get("跟踪标的")
            if not tracking or str(tracking) in ("--", "", "nan"):
                return None

            tracking_clean = str(tracking).strip()

            # Try direct match
            if tracking_clean in INDEX_NAME_TO_SECID:
                return INDEX_NAME_TO_SECID[tracking_clean]

            # Try partial match
            for name, index_info in INDEX_NAME_TO_SECID.items():
                if name in tracking_clean or tracking_clean in name:
                    return index_info

            logger.warning("Unknown tracking index for %s: %s", symbol, tracking_clean)
            return None
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch tracking index for %s: %s", symbol, e)
            return None

    def detect_index_from_name(self, fund_name: str) -> IndexInfo | None:
        """Fallback: detect tracking index from fund name (e.g. '天弘沪深300ETF联接C')."""
        for name, index_info in INDEX_NAME_TO_SECID.items():
            # Skip generic names like "上证指数" that could match too broadly
            if len(name) >= 3 and name in fund_name:
                return index_info
        return None

    @_retry()
    def fetch_index_prices(self, secids: list[str]) -> dict[str, IndexPrice]:
        """Fetch real-time index prices using Sina API, with Tencent fallback."""
        if not secids:
            return {}
        try:
            # Convert "1.000300" -> "s_sh000300", "0.399006" -> "s_sz399006"
            sina_to_secid = {}
            sina_codes = []
            for s in secids:
                if "." not in s:
                    continue
                market, code = s.split(".", 1)
                prefix = "s_sh" if market == "1" else "s_sz"
                sina_code = f"{prefix}{code}"
                sina_to_secid[sina_code] = s
                sina_codes.append(sina_code)

            resp = _requests.get(
                "https://hq.sinajs.cn/?list=" + ",".join(sina_codes),
                timeout=10,
                headers={"Referer": "https://finance.sina.com.cn/"},
            )
            resp.encoding = "gbk"
            result = {}
            for line in resp.text.splitlines():
                # Format: var hq_str_s_sh000300="沪深300,4936.52,-15.32,-0.31,1828773,54426851";
                if "=" not in line or '"' not in line:
                    continue
                var_name, _, payload = line.partition("=")
                sina_code = var_name.replace("var hq_str_", "").strip()
                payload = payload.strip().rstrip(";").strip('"')
                parts = payload.split(",")
                if len(parts) < 4 or not parts[0]:
                    continue
                secid = sina_to_secid.get(sina_code)
                if not secid:
                    continue
                try:
                    point = float(parts[1]) if parts[1] else 0
                    change_pct = float(parts[3])
                except (ValueError, IndexError):
                    continue
                # Sina sometimes returns "name,0,0,0" for indices it knows but has no data for.
                # In that case skip — we'll try Tencent below.
                if point == 0 and change_pct == 0:
                    continue
                result[secid] = IndexPrice(
                    secid=secid,
                    name=parts[0],
                    change_pct=change_pct,
                )

            # Fallback to Tencent for any secid we didn't get
            missing = [s for s in secids if s not in result]
            if missing:
                tencent_result = self._fetch_index_prices_tencent(missing)
                result.update(tencent_result)
            return result
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch index prices: %s", e)
            return {}

    def _fetch_index_prices_tencent(self, secids: list[str]) -> dict[str, IndexPrice]:
        """Tencent finance API fallback for indices not available on Sina."""
        try:
            # Format: 1.000300 -> s_sh000300, 0.399006 -> s_sz399006
            tencent_to_secid = {}
            tencent_codes = []
            for s in secids:
                if "." not in s:
                    continue
                market, code = s.split(".", 1)
                prefix = "s_sh" if market == "1" else "s_sz"
                tcode = f"{prefix}{code}"
                tencent_to_secid[tcode] = s
                tencent_codes.append(tcode)

            resp = _requests.get(
                "https://qt.gtimg.cn/q=" + ",".join(tencent_codes),
                timeout=10,
                headers={"Referer": "https://finance.qq.com/"},
            )
            resp.encoding = "gbk"
            result = {}
            for line in resp.text.splitlines():
                # Format: v_s_sh000922="1~中证红利~000922~5654.20~-26.17~-0.46~50840733~5789729~~160913.81~ZS~";
                if "=" not in line or '"' not in line:
                    continue
                var_name, _, payload = line.partition("=")
                tcode = var_name.replace("v_", "").strip()
                payload = payload.strip().rstrip(";").strip('"')
                if not payload or "pv_none_match" in tcode:
                    continue
                parts = payload.split("~")
                if len(parts) < 6:
                    continue
                secid = tencent_to_secid.get(tcode)
                if not secid:
                    continue
                try:
                    change_pct = float(parts[5])
                except (ValueError, IndexError):
                    continue
                result[secid] = IndexPrice(
                    secid=secid,
                    name=parts[1],
                    change_pct=change_pct,
                )
            return result
        except Exception as e:
            logger.error("Tencent index fallback failed: %s", e)
            return {}

    @_retry()
    def fetch_fund_list(self) -> list[FundBasicInfo]:
        try:
            df = ak.fund_name_em()
            if df is None or df.empty:
                return []

            return [
                FundBasicInfo(
                    code=str(row["基金代码"]),
                    name=str(row["基金简称"]),
                    fund_type=str(row["基金类型"]) if pd.notna(row.get("基金类型")) else None,
                )
                for _, row in df.iterrows()
            ]
        except _RETRYABLE:
            raise
        except Exception as e:
            logger.error("Failed to fetch fund list: %s", e)
            return []


akshare_client = AkshareClient()
