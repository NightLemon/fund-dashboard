from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import FundCodePath, require_active_fund
from app.database import get_db
from app.models.fund import EstimationSnapshot, Fund
from app.schemas.fund import (
    FundEstimationDetail,
    FundWithEstimation,
    IntradayPoint,
    StockContribution,
    SystemStatus,
)
from app.services.estimation_engine import estimation_engine
from app.services.holdings_service import holdings_service
from app.services.price_service import price_service
from app.utils.market_calendar import is_market_open, market_now

router = APIRouter(prefix="/estimation", tags=["estimation"])


@router.get("/status", response_model=SystemStatus)
async def get_system_status(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Fund).where(Fund.is_active == True)
    )
    count = len(result.scalars().all())
    return SystemStatus(
        market_open=is_market_open(),
        tracked_fund_count=count,
        last_price_refresh=price_service.last_refresh,
        unique_stocks_count=len(holdings_service.get_unique_stocks()),
    )


@router.get("", response_model=list[FundWithEstimation])
async def get_all_estimations(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Fund).where(Fund.is_active == True)
    )
    funds = {f.code: f for f in result.scalars().all()}
    items = []
    for code, est in estimation_engine.get_all_estimations().items():
        f = funds.get(code)
        if not f:
            continue
        items.append(FundWithEstimation(
            code=code,
            name=f.name,
            fund_type=f.fund_type,
            base_nav=est.base_nav,
            estimated_nav=est.estimated_nav,
            estimated_change_pct=est.estimated_change_pct,
            disclosed_stock_weight=est.disclosed_stock_weight,
            updated_at=est.timestamp,
            is_index_fund=est.is_index_fund,
            tracking_index_name=est.tracking_index_name,
            method=est.method,
            input_run_ids=est.input_run_ids,
            as_of=est.timestamp,
            coverage_pct=est.disclosed_stock_weight,
            quality_flags=est.quality_flags,
        ))
    return items


@router.get("/{code}", response_model=FundEstimationDetail)
async def get_estimation_detail(code: FundCodePath, db: AsyncSession = Depends(get_db)):
    fund = await require_active_fund(code, db)

    est = estimation_engine.get_estimation(code)
    if not est:
        raise HTTPException(404, f"No estimation available for {code}")

    return FundEstimationDetail(
        fund_code=code,
        fund_name=fund.name,
        base_nav=est.base_nav,
        estimated_nav=est.estimated_nav,
        estimated_change_pct=est.estimated_change_pct,
        disclosed_stock_weight=est.disclosed_stock_weight,
        holdings_quarter=est.holdings_quarter,
        stock_contributions=[
            StockContribution(
                code=s.code, name=s.name, weight=s.weight,
                change_pct=s.change_pct, contribution=s.contribution,
            )
            for s in est.stock_contributions
        ],
        updated_at=est.timestamp,
        is_index_fund=est.is_index_fund,
        tracking_index_name=est.tracking_index_name,
        method=est.method,
        input_run_ids=est.input_run_ids,
        as_of=est.timestamp,
        coverage_pct=est.disclosed_stock_weight,
        quality_flags=est.quality_flags,
    )


@router.get("/{code}/intraday", response_model=list[IntradayPoint])
async def get_intraday(code: FundCodePath, db: AsyncSession = Depends(get_db)):
    await require_active_fund(code, db)
    today = market_now().replace(hour=0, minute=0, second=0, microsecond=0)
    result = await db.execute(
        select(EstimationSnapshot)
        .where(and_(
            EstimationSnapshot.fund_code == code,
            EstimationSnapshot.snapshot_time >= today,
        ))
        .order_by(EstimationSnapshot.snapshot_time)
    )
    rows = result.scalars().all()
    return [
        IntradayPoint(
            time=r.snapshot_time,
            estimated_nav=r.estimated_nav,
            estimated_change_pct=r.estimated_change_pct,
        )
        for r in rows
    ]
