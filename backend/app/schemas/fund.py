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


# ---- Portfolio / Position schemas ----

class PositionCreate(BaseModel):
    fund_code: str = Field(pattern=r"^\d{6}$")
    shares: float = Field(gt=0)
    avg_cost: float = Field(gt=0)


class PositionUpdate(BaseModel):
    shares: float | None = Field(default=None, gt=0)
    avg_cost: float | None = Field(default=None, gt=0)


class PositionInfo(BaseModel):
    id: int
    fund_code: str
    fund_name: str
    shares: float
    avg_cost: float
    cost_value: float
    current_nav: float | None = None
    current_value: float | None = None
    profit_loss: float | None = None
    profit_loss_pct: float | None = None


class PortfolioSummary(BaseModel):
    positions: list[PositionInfo]
    total_cost: float
    total_value: float | None = None
    total_profit_loss: float | None = None
    total_profit_loss_pct: float | None = None
