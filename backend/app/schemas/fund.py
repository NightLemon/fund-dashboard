from datetime import datetime

from pydantic import BaseModel, Field


class FundCreate(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")


class FundInfo(BaseModel):
    code: str
    name: str
    fund_type: str | None = None
    is_active: bool = True


class FundWithEstimation(FundInfo):
    base_nav: float | None = None
    estimated_nav: float | None = None
    estimated_change_pct: float | None = None
    disclosed_stock_weight: float | None = None
    updated_at: datetime | None = None
    is_index_fund: bool = False
    tracking_index_name: str | None = None


class StockContribution(BaseModel):
    code: str
    name: str
    weight: float
    change_pct: float
    contribution: float  # basis points


class FundEstimationDetail(BaseModel):
    fund_code: str
    fund_name: str
    base_nav: float
    estimated_nav: float
    estimated_change_pct: float
    disclosed_stock_weight: float
    holdings_quarter: str
    stock_contributions: list[StockContribution]
    updated_at: datetime
    is_index_fund: bool = False
    tracking_index_name: str | None = None


class IntradayPoint(BaseModel):
    time: datetime
    estimated_nav: float
    estimated_change_pct: float


class HoldingItem(BaseModel):
    stock_code: str
    stock_name: str
    weight_pct: float
    current_price: float | None = None
    change_pct: float | None = None
    contribution: float | None = None


class NAVHistoryItem(BaseModel):
    date: str
    unit_nav: float
    cumulative_nav: float | None = None
    daily_change_pct: float | None = None


class FundSearchResult(BaseModel):
    code: str
    name: str
    fund_type: str | None = None


class SystemStatus(BaseModel):
    market_open: bool
    tracked_fund_count: int
    last_price_refresh: datetime | None = None
    unique_stocks_count: int
