from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


FUND_CODE_PATTERN = r"^[0-9]{6}$"
FundCode = Annotated[str, Field(pattern=FUND_CODE_PATTERN, min_length=6, max_length=6)]


class FundCreate(BaseModel):
    code: FundCode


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
    method: str | None = None
    input_run_ids: list[str] = Field(default_factory=list)
    as_of: datetime | None = None
    coverage_pct: float | None = None
    quality_flags: list[str] = Field(default_factory=list)


class StockContribution(BaseModel):
    code: str
    name: str
    weight: float
    change_pct: float
    contribution: float  # percentage points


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
    method: str | None = None
    input_run_ids: list[str] = Field(default_factory=list)
    as_of: datetime | None = None
    coverage_pct: float | None = None
    quality_flags: list[str] = Field(default_factory=list)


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
    code: FundCode
    name: str = Field(min_length=1)
    fund_type: str | None = None


class SystemStatus(BaseModel):
    market_open: bool
    tracked_fund_count: int
    last_price_refresh: datetime | None = None
    unique_stocks_count: int


# ---- Portfolio / Position schemas ----

class PositionCreate(BaseModel):
    fund_code: FundCode
    shares: float = Field(gt=0, allow_inf_nan=False)
    avg_cost: float = Field(gt=0, allow_inf_nan=False)


class PositionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shares: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    avg_cost: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def require_update(self) -> "PositionUpdate":
        if self.shares is None and self.avg_cost is None:
            raise ValueError("At least one of shares or avg_cost must be provided and non-null")
        return self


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
