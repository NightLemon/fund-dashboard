import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import FundCodePath, fund_lock, require_active_fund
from app.database import get_db
from app.schemas.fund import HoldingItem, NAVHistoryItem
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/funds", tags=["holdings"])


@router.get("/{code}/holdings", response_model=list[HoldingItem])
async def get_holdings(code: FundCodePath, db: AsyncSession = Depends(get_db)):
    await require_active_fund(code, db)

    holdings = holdings_service.holdings_index.get(code, [])
    items = []
    for h in holdings:
        sp = price_service.get_stock_price(h.stock_code)
        est = None
        if sp:
            est = round((h.weight_pct / 100.0) * (sp.change_pct / 100.0) * 100, 4)
        items.append(HoldingItem(
            stock_code=h.stock_code,
            stock_name=h.stock_name,
            weight_pct=h.weight_pct,
            current_price=sp.price if sp else None,
            change_pct=sp.change_pct if sp else None,
            contribution=est,
        ))
    return items


@router.get("/{code}/nav-history", response_model=list[NAVHistoryItem])
async def get_nav_history(code: FundCodePath, days: int = Query(default=30, ge=1, le=365), db: AsyncSession = Depends(get_db)):
    await require_active_fund(code, db)
    history = await nav_service.get_nav_history(code, days, db)
    return [
        NAVHistoryItem(
            date=h["date"],
            unit_nav=h["unit_nav"],
            cumulative_nav=h.get("cumulative_nav"),
            daily_change_pct=h.get("daily_change_pct"),
        )
        for h in history
    ]


@router.post("/{code}/refresh-holdings")
async def refresh_holdings(code: FundCodePath, db: AsyncSession = Depends(get_db)):
    # A manual refresh must not race removal and repopulate the deleted cache.
    async with fund_lock(code):
        await require_active_fund(code, db)
        try:
            records = await holdings_service.refresh_holdings(code, db)
        except Exception as exc:
            await db.rollback()
            logger.warning("Holdings refresh failed for %s: %s", code, exc)
            raise HTTPException(503, "Holdings are temporarily unavailable; please retry") from exc
        if not records:
            raise HTTPException(503, "No holdings returned by the upstream provider; existing holdings were retained")
        return {"ok": True, "count": len(records), "quarter": records[0].quarter}
