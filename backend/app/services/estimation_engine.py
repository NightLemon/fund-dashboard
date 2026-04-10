import logging
from dataclasses import dataclass, field
from datetime import datetime

from app.services.holdings_service import holdings_service, HoldingRecord
from app.services.nav_service import nav_service
from app.services.price_service import price_service

logger = logging.getLogger(__name__)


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

    def register_index_fund(self, fund_code: str, secid: str, index_name: str):
        self._index_funds[fund_code] = (secid, index_name)

    def unregister_index_fund(self, fund_code: str):
        self._index_funds.pop(fund_code, None)

    def get_needed_index_secids(self) -> list[str]:
        return list(set(secid for secid, _ in self._index_funds.values()))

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
        stock_contribution = 0.0
        per_stock: list[StockContributionData] = []

        for h in holdings:
            change_pct = stock_changes.get(h.stock_code, 0.0)
            contribution = (h.weight_pct / 100.0) * (change_pct / 100.0)
            stock_contribution += contribution
            per_stock.append(StockContributionData(
                code=h.stock_code,
                name=h.stock_name,
                weight=h.weight_pct,
                change_pct=change_pct,
                contribution=round(contribution * 100, 4),
            ))

        per_stock.sort(key=lambda x: abs(x.contribution), reverse=True)

        estimated_nav = round(base_nav * (1 + stock_contribution), 4)
        estimated_change_pct = round(stock_contribution * 100, 4)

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
