import logging
from dataclasses import dataclass, field
from datetime import datetime

from app.services.holdings_service import holdings_service, HoldingRecord
from app.services.nav_service import nav_service
from app.services.price_service import price_service

logger = logging.getLogger(__name__)


def _assumed_stock_allocation(fund_type: str | None) -> float:
    """Assumed total stock allocation (%) by fund category. Used to extrapolate
    estimation from disclosed top-10 holdings to full portfolio."""
    if not fund_type:
        return 85.0
    if "股票" in fund_type and "混合" not in fund_type:
        return 92.0
    if "偏股" in fund_type or ("混合" in fund_type and "偏债" not in fund_type and "平衡" not in fund_type):
        return 85.0
    if "平衡" in fund_type:
        return 55.0
    if "偏债" in fund_type:
        return 25.0
    if "债券" in fund_type:
        return 10.0
    return 85.0


# Keyword → (secid, index name) for inferring industry index of active funds.
# Used to estimate the undisclosed stock portion when we have no holding data for it.
_INDUSTRY_KEYWORDS: list[tuple[str, str, str]] = [
    ("医疗", "1.000933", "中证医药"),
    ("医药", "1.000933", "中证医药"),
    ("生物", "1.000933", "中证医药"),
    ("健康", "1.000933", "中证医药"),
    ("白酒", "0.399997", "中证白酒"),
    ("消费", "1.000932", "中证消费"),
    ("食品", "1.000932", "中证消费"),
    ("新能源", "0.399812", "国证新能源"),
    ("光伏", "0.931151", "中证光伏"),
    ("电池", "0.399812", "国证新能源"),
    ("半导体", "0.931865", "中证半导体"),
    ("芯片", "0.931865", "中证半导体"),
    ("科技", "0.399806", "深证科技"),
    ("互联网", "1.931481", "中证互联网"),
    ("移动互联", "1.931481", "中证互联网"),
    ("5G", "0.931079", "中证5G"),
    ("金融", "0.399986", "中证全指金融"),
    ("银行", "0.399986", "中证全指金融"),
    ("军工", "0.399959", "中证军工"),
    ("国防", "0.399959", "中证军工"),
    ("环保", "0.399806", "中证环保"),
    ("地产", "1.000952", "中证地产"),
    # Generic growth/value fallback
    ("成长", "0.399006", "创业板指"),
    ("价值", "1.000300", "沪深300"),
    ("蓝筹", "1.000300", "沪深300"),
]


def _detect_industry_index(fund_name: str) -> tuple[str, str] | None:
    """Return (secid, name) for an industry index inferred from the fund name."""
    for keyword, secid, idx_name in _INDUSTRY_KEYWORDS:
        if keyword in fund_name:
            return secid, idx_name
    return None


@dataclass
class StockContributionData:
    code: str
    name: str
    weight: float
    change_pct: float
    contribution: float  # percentage points


@dataclass
class FundEstimation:
    fund_code: str
    base_nav: float
    estimated_nav: float
    estimated_change_pct: float
    disclosed_stock_weight: float
    holdings_quarter: str
    stock_contributions: list[StockContributionData] = field(default_factory=list)
    timestamp: datetime = field(default_factory=datetime.now)
    is_index_fund: bool = False
    tracking_index_name: str | None = None


class EstimationEngine:
    def __init__(self):
        self._estimations: dict[str, FundEstimation] = {}
        # fund_code -> (secid, index_name)
        self._index_funds: dict[str, tuple[str, str]] = {}
        # fund_code -> fund_type (for assumed stock allocation)
        self._fund_types: dict[str, str] = {}
        # fund_code -> (industry_secid, industry_name) for active funds
        self._industry_indices: dict[str, tuple[str, str]] = {}

    def register_index_fund(self, fund_code: str, secid: str, index_name: str):
        self._index_funds[fund_code] = (secid, index_name)

    def unregister_index_fund(self, fund_code: str):
        self._index_funds.pop(fund_code, None)

    def register_fund_type(self, fund_code: str, fund_type: str):
        self._fund_types[fund_code] = fund_type

    def register_industry_index(self, fund_code: str, secid: str, name: str):
        self._industry_indices[fund_code] = (secid, name)

    def auto_detect_industry(self, fund_code: str, fund_name: str):
        """Infer and register an industry index from the fund name (for active funds)."""
        if fund_code in self._index_funds:
            return  # Already an index fund — no need for proxy
        match = _detect_industry_index(fund_name)
        if match:
            self._industry_indices[fund_code] = match

    def get_needed_index_secids(self) -> list[str]:
        secids = set(secid for secid, _ in self._index_funds.values())
        secids.update(secid for secid, _ in self._industry_indices.values())
        return list(secids)

    def estimate_all(self) -> dict[str, FundEstimation]:
        unique_stocks = holdings_service.get_unique_stocks()
        stock_changes = price_service.get_stock_changes(unique_stocks)

        for fund_code, holdings in holdings_service.holdings_index.items():
            quarter = holdings_service.holdings_quarter.get(fund_code, "")

            if fund_code in self._index_funds:
                secid, index_name = self._index_funds[fund_code]
                est = self._estimate_index_fund(fund_code, secid, index_name, quarter)
            else:
                est = self._estimate_single(fund_code, holdings, stock_changes, quarter)

            if est:
                self._estimations[fund_code] = est

        # Also estimate index funds that may not have holdings loaded
        for fund_code, (secid, index_name) in self._index_funds.items():
            if fund_code not in self._estimations:
                quarter = holdings_service.holdings_quarter.get(fund_code, "")
                est = self._estimate_index_fund(fund_code, secid, index_name, quarter)
                if est:
                    self._estimations[fund_code] = est

        return self._estimations

    def _estimate_index_fund(
        self,
        fund_code: str,
        secid: str,
        index_name: str,
        quarter: str,
    ) -> FundEstimation | None:
        base_nav = nav_service.get_previous_nav(fund_code)
        if base_nav is None or base_nav <= 0:
            return None

        index_change = price_service.get_index_change(secid)
        if index_change is None:
            logger.warning("No index price for %s (secid=%s)", fund_code, secid)
            return None

        # Index funds typically have 95%+ exposure to the tracking index
        # Use the index change directly as the estimate
        estimated_change_pct = round(index_change, 4)
        estimated_nav = round(base_nav * (1 + index_change / 100.0), 4)

        return FundEstimation(
            fund_code=fund_code,
            base_nav=base_nav,
            estimated_nav=estimated_nav,
            estimated_change_pct=estimated_change_pct,
            disclosed_stock_weight=100.0,  # tracking index = full coverage
            holdings_quarter=quarter,
            stock_contributions=[
                StockContributionData(
                    code=secid,
                    name=index_name,
                    weight=100.0,
                    change_pct=index_change,
                    contribution=round(index_change, 4),
                )
            ],
            timestamp=datetime.now(),
            is_index_fund=True,
            tracking_index_name=index_name,
        )

    def _estimate_single(
        self,
        fund_code: str,
        holdings: list[HoldingRecord],
        stock_changes: dict[str, float],
        quarter: str,
    ) -> FundEstimation | None:
        base_nav = nav_service.get_previous_nav(fund_code)
        if base_nav is None or base_nav <= 0:
            return None

        total_stock_weight = sum(h.weight_pct for h in holdings)
        disclosed_contribution = 0.0  # as fraction (e.g. 0.01 = 1%)
        per_stock: list[StockContributionData] = []

        for h in holdings:
            change_pct = stock_changes.get(h.stock_code, 0.0)
            contribution = (h.weight_pct / 100.0) * (change_pct / 100.0)
            disclosed_contribution += contribution
            per_stock.append(StockContributionData(
                code=h.stock_code,
                name=h.stock_name,
                weight=h.weight_pct,
                change_pct=change_pct,
                contribution=round(contribution * 100, 4),
            ))

        per_stock.sort(key=lambda x: abs(x.contribution), reverse=True)

        # --- Estimate the undisclosed stock portion ---
        # Assume fund has X% in stocks (X depends on fund_type).
        # If we only disclosed Y%, we estimate the remaining (X - Y)% using:
        #  (a) an industry index proxy if we have one for this fund
        #  (b) otherwise, the average behavior of the disclosed top-10
        fund_type = self._fund_types.get(fund_code)
        assumed_alloc = _assumed_stock_allocation(fund_type)
        undisclosed_weight = max(0.0, assumed_alloc - total_stock_weight)
        undisclosed_contribution = 0.0

        if undisclosed_weight > 0:
            industry = self._industry_indices.get(fund_code)
            if industry:
                industry_change = price_service.get_index_change(industry[0])
                if industry_change is not None:
                    undisclosed_contribution = (undisclosed_weight / 100.0) * (industry_change / 100.0)
            elif total_stock_weight > 0:
                # Fallback: assume the undisclosed stocks behave like the disclosed average
                avg_change = disclosed_contribution / (total_stock_weight / 100.0)
                undisclosed_contribution = (undisclosed_weight / 100.0) * avg_change

        total_contribution = disclosed_contribution + undisclosed_contribution

        estimated_nav = round(base_nav * (1 + total_contribution), 4)
        estimated_change_pct = round(total_contribution * 100, 4)

        return FundEstimation(
            fund_code=fund_code,
            base_nav=base_nav,
            estimated_nav=estimated_nav,
            estimated_change_pct=estimated_change_pct,
            disclosed_stock_weight=round(total_stock_weight, 2),
            holdings_quarter=quarter,
            stock_contributions=per_stock,
            timestamp=datetime.now(),
        )

    def get_estimation(self, fund_code: str) -> FundEstimation | None:
        return self._estimations.get(fund_code)

    def get_all_estimations(self) -> dict[str, FundEstimation]:
        return self._estimations


estimation_engine = EstimationEngine()
