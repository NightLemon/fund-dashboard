import logging
import math

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import FundCodePath, SafeValidationRoute, fund_lock, require_active_fund
from app.database import get_db
from app.models.fund import Fund, UserPosition
from app.schemas.fund import (
    PositionCreate,
    PositionUpdate,
    PositionInfo,
    PortfolioSummary,
)
from app.services.estimation_engine import estimation_engine
from app.services.nav_service import nav_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/portfolio", tags=["portfolio"], route_class=SafeValidationRoute)


def _build_position_info(
    pos: UserPosition, fund_name: str, current_nav: float | None
) -> PositionInfo:
    cost_value = pos.shares * pos.avg_cost
    current_value = pos.shares * current_nav if current_nav is not None else None
    profit_loss = current_value - cost_value if current_value is not None else None
    profit_loss_pct = (
        profit_loss / cost_value * 100
        if profit_loss is not None and cost_value > 0
        else None
    )
    return PositionInfo(
        id=pos.id,
        fund_code=pos.fund_code,
        fund_name=fund_name,
        shares=pos.shares,
        avg_cost=pos.avg_cost,
        cost_value=cost_value,
        current_nav=current_nav,
        current_value=current_value,
        profit_loss=profit_loss,
        profit_loss_pct=profit_loss_pct,
    )


def _get_current_nav(fund_code: str) -> float | None:
    est = estimation_engine.get_estimation(fund_code)
    if est and est.estimated_nav is not None and math.isfinite(est.estimated_nav) and est.estimated_nav > 0:
        return est.estimated_nav
    nav = nav_service.get_published_nav(fund_code)
    return nav if nav is not None and math.isfinite(nav) and nav > 0 else None


@router.get("", response_model=PortfolioSummary)
async def get_portfolio(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserPosition))
    positions = result.scalars().all()

    # Batch-load fund names
    codes = [p.fund_code for p in positions]
    fund_map: dict[str, str] = {}
    if codes:
        fund_result = await db.execute(select(Fund).where(Fund.code.in_(codes)))
        for f in fund_result.scalars().all():
            fund_map[f.code] = f.name

    infos: list[PositionInfo] = []
    total_cost = 0.0
    total_value = 0.0
    all_valued = bool(positions)

    for pos in positions:
        nav = _get_current_nav(pos.fund_code)
        info = _build_position_info(pos, fund_map.get(pos.fund_code, pos.fund_code), nav)
        infos.append(info)
        total_cost += info.cost_value
        if info.current_value is not None:
            total_value += info.current_value
        else:
            all_valued = False

    total_pl = total_value - total_cost if all_valued else None
    total_pl_pct = total_pl / total_cost * 100 if total_pl is not None and total_cost > 0 else None

    return PortfolioSummary(
        positions=infos,
        total_cost=total_cost,
        total_value=total_value if all_valued else None,
        total_profit_loss=total_pl,
        total_profit_loss_pct=total_pl_pct,
    )


@router.post("", response_model=PositionInfo, status_code=201)
async def add_position(body: PositionCreate, db: AsyncSession = Depends(get_db)):
    # Share the removal lock so a position cannot be created after DELETE's check.
    async with fund_lock(body.fund_code):
        fund = await require_active_fund(body.fund_code, db)
        existing = await db.execute(
            select(UserPosition).where(UserPosition.fund_code == body.fund_code)
        )
        pos = existing.scalar_one_or_none()
        if pos:
            pos.shares = body.shares
            pos.avg_cost = body.avg_cost
        else:
            pos = UserPosition(
                fund_code=body.fund_code,
                shares=body.shares,
                avg_cost=body.avg_cost,
            )
            db.add(pos)
        await db.commit()
        await db.refresh(pos)
        nav = _get_current_nav(pos.fund_code)
        return _build_position_info(pos, fund.name, nav)


@router.put("/{fund_code}", response_model=PositionInfo)
async def update_position(
    fund_code: FundCodePath, body: PositionUpdate, db: AsyncSession = Depends(get_db)
):
    async with fund_lock(fund_code):
        result = await db.execute(
            select(UserPosition).where(UserPosition.fund_code == fund_code)
        )
        pos = result.scalar_one_or_none()
        if not pos:
            raise HTTPException(404, "Position not found")
        if body.shares is not None:
            pos.shares = body.shares
        if body.avg_cost is not None:
            pos.avg_cost = body.avg_cost
        await db.commit()
        await db.refresh(pos)
        fund = await db.get(Fund, fund_code)
        fund_name = fund.name if fund else fund_code
        nav = _get_current_nav(fund_code)
        return _build_position_info(pos, fund_name, nav)


@router.delete("/{fund_code}", status_code=204)
async def delete_position(
    fund_code: FundCodePath, db: AsyncSession = Depends(get_db)
):
    async with fund_lock(fund_code):
        result = await db.execute(
            delete(UserPosition).where(UserPosition.fund_code == fund_code)
        )
        if result.rowcount == 0:
            raise HTTPException(404, "Position not found")
        await db.commit()
