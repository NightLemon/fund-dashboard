import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import isfinite

from app.services.holdings_service import holdings_service, HoldingRecord
from app.services.nav_service import nav_service
from app.services.price_service import MAX_PRICE_AGE, price_service
from app.utils.market_calendar import market_now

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


# Keep only unambiguous existing sector mappings. Conflicting/unverified codes
# (e.g. technology -> 399806, actually environmental protection), and generic
# growth/value themes, must use the disclosed-holdings average instead of a guess.
_INDUSTRY_KEYWORDS: list[tuple[str, str, str]] = [
    ("白酒", "0.399997", "中证白酒"),
    ("消费", "1.000932", "中证消费"),
    ("食品", "1.000932", "中证消费"),
    ("银行", "0.399986", "中证银行"),
    ("环保", "0.399806", "中证环保"),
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
    timestamp: datetime = field(default_factory=lambda: market_now())
    is_index_fund: bool = False
    tracking_index_name: str | None = None
    method: str = "holdings_model"
    input_run_ids: list[str] = field(default_factory=list)
    quality_flags: list[str] = field(default_factory=lambda: ["model_estimate"])
    # Internal source receipts, not part of API serialization. Empty for legacy
    # manually constructed estimates; generated estimates validate them on read.
    _price_inputs: dict[tuple[str, str], datetime] = field(default_factory=dict, repr=False, compare=False)


class EstimationEngine:
    def __init__(self):
        self._estimations: dict[str, FundEstimation] = {}
        # fund_code -> (secid, index_name)
        self._index_funds: dict[str, tuple[str, str]] = {}
        # fund_code -> fund_type (for assumed stock allocation)
        self._fund_types: dict[str, str] = {}
        # fund_code -> (industry_secid, industry_name) for active funds
        self._industry_indices: dict[str, tuple[str, str]] = {}
        self._initializing: set[str] = set()

    def begin_initialization(self, fund_code: str):
        self._initializing.add(fund_code)
        self._estimations.pop(fund_code, None)

    def end_initialization(self, fund_code: str):
        self._initializing.discard(fund_code)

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
        else:
            self._industry_indices.pop(fund_code, None)

    def get_needed_index_secids(self) -> list[str]:
        secids = set(secid for secid, _ in self._index_funds.values())
        secids.update(secid for secid, _ in self._industry_indices.values())
        return list(secids)

    def estimate_all(self) -> dict[str, FundEstimation]:
        unique_stocks = holdings_service.get_unique_stocks()
        stock_changes = price_service.get_stock_changes(unique_stocks)
        estimations: dict[str, FundEstimation] = {}

        for fund_code, holdings in holdings_service.holdings_index.items():
            if fund_code in self._initializing:
                continue
            if fund_code in self._index_funds:
                continue  # Every registered index fund is evaluated below.
            quarter = holdings_service.holdings_quarter.get(fund_code, "")
            est = self._estimate_single(fund_code, holdings, stock_changes, quarter)
            if est is not None:
                updated_at = {
                    h.stock_code: price_service.get_stock_updated_at(h.stock_code)
                    for h in holdings
                }
                if all(stamp is not None for stamp in updated_at.values()):
                    # Recalculation is not a new quote. Use the oldest input's
                    # receipt time so repeated calculations cannot renew its TTL.
                    est._price_inputs.update({
                        ("stock", code): stamp for code, stamp in updated_at.items()
                        if stamp is not None
                    })
                    est.timestamp = min(est._price_inputs.values())
                    estimations[fund_code] = est

        # Recompute ALL index funds every round, including those without holdings.
        for fund_code, (secid, index_name) in self._index_funds.items():
            if fund_code in self._initializing:
                continue
            quarter = holdings_service.holdings_quarter.get(fund_code, "")
            est = self._estimate_index_fund(fund_code, secid, index_name, quarter)
            if est is not None:
                estimations[fund_code] = est

        # Failed/missing inputs and removed funds must not retain old estimates.
        self._estimations = estimations
        return self._estimations

    def _estimate_index_fund(
        self,
        fund_code: str,
        secid: str,
        index_name: str,
        quarter: str,
    ) -> FundEstimation | None:
        if not nav_service.can_estimate(fund_code):
            return None
        base_nav = nav_service.get_previous_nav(fund_code)
        if base_nav is None or not isfinite(base_nav) or base_nav <= 0:
            return None

        index_change = price_service.get_index_change(secid)
        updated_at = price_service.get_index_updated_at(secid)
        if index_change is None or not isfinite(index_change) or updated_at is None:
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
            timestamp=updated_at,
            is_index_fund=True,
            tracking_index_name=index_name,
            method="tracking_index_model",
            quality_flags=["model_estimate", "tracking_index_proxy"],
            _price_inputs={("index", secid): updated_at},
        )

    def _estimate_single(
        self,
        fund_code: str,
        holdings: list[HoldingRecord],
        stock_changes: dict[str, float],
        quarter: str,
    ) -> FundEstimation | None:
        if not nav_service.can_estimate(fund_code):
            return None
        base_nav = nav_service.get_previous_nav(fund_code)
        if base_nav is None or not isfinite(base_nav) or base_nav <= 0 or not holdings:
            return None

        if any(not isfinite(h.weight_pct) or h.weight_pct < 0 for h in holdings):
            return None
        total_stock_weight = sum(h.weight_pct for h in holdings)
        if not isfinite(total_stock_weight) or total_stock_weight <= 0:
            return None
        disclosed_contribution = 0.0  # as fraction (e.g. 0.01 = 1%)
        per_stock: list[StockContributionData] = []

        # Any market (including HK) is usable when a quote exists. This is still
        # a simple daily-return model: QDII FX, market-date differences, and
        # overseas allocation/derivatives are NOT modeled.
        for h in holdings:
            change_pct = stock_changes.get(h.stock_code)
            if change_pct is None or not isfinite(change_pct):
                logger.warning("No stock price for %s (stock=%s)", fund_code, h.stock_code)
                # Do not publish a partial estimate or fabricate zero returns.
                return None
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
        timestamp = market_now()
        price_inputs: dict[tuple[str, str], datetime] = {}

        if undisclosed_weight > 0:
            industry = self._industry_indices.get(fund_code)
            industry_change = None
            industry_updated_at = None
            if industry:
                industry_change = price_service.get_index_change(industry[0])
                industry_updated_at = price_service.get_index_updated_at(industry[0])
            if industry_change is not None and isfinite(industry_change) and industry_updated_at is not None:
                undisclosed_contribution = (undisclosed_weight / 100.0) * (industry_change / 100.0)
                timestamp = industry_updated_at
                price_inputs[("index", industry[0])] = industry_updated_at
            else:
                # Fallback: assume the undisclosed stocks behave like the disclosed average
                # Also applies when a configured industry index has no fresh quote.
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
            timestamp=timestamp,
            method="holdings_model",
            quality_flags=["model_estimate", "disclosed_holdings_extrapolation"],
            _price_inputs=price_inputs,
        )

    def get_estimation(self, fund_code: str) -> FundEstimation | None:
        if fund_code in self._initializing or not nav_service.can_estimate(fund_code):
            self._estimations.pop(fund_code, None)
            return None
        est = self._estimations.get(fund_code)
        if est is None:
            return None
        if not timedelta(0) <= market_now() - est.timestamp < MAX_PRICE_AGE:
            self._estimations.pop(fund_code, None)
            return None
        for (source, code), used_at in est._price_inputs.items():
            current_at = (
                price_service.get_stock_updated_at(code) if source == "stock"
                else price_service.get_index_updated_at(code)
            )
            if current_at != used_at:
                # A failed/partial refresh must stop publication even before
                # the caller reaches its next estimate_all() invocation.
                self._estimations.pop(fund_code, None)
                return None
        return est

    def get_all_estimations(self) -> dict[str, FundEstimation]:
        # Expire on read as well: the scheduler may be paused outside market hours.
        for fund_code in list(self._estimations):
            self.get_estimation(fund_code)
        return self._estimations


estimation_engine = EstimationEngine()
