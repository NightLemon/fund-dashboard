from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.fund import Fund
from app.schemas.fund import HoldingItem, NAVHistoryItem
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service

router = APIRouter(prefix="/funds", tags=["holdings"])


@router.get("/{code}/holdings", response_model=list[HoldingItem])
async def get_holdings(code: str, db: AsyncSession = Depends(get_db)):
    fund = await db.get(Fund, code)
    if not fund:
        raise HTTPException(404, f"Fund {code} not found")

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
async def get_nav_history(code: str, days: int = Query(default=30, ge=1, le=365), db: AsyncSession = Depends(get_db)):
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
async def refresh_holdings(code: str, db: AsyncSession = Depends(get_db)):
    fund = await db.get(Fund, code)
    if not fund:
        raise HTTPException(404, f"Fund {code} not found")

    records = await holdings_service.refresh_holdings(code, db)
    return {"ok": True, "count": len(records), "quarter": records[0].quarter if records else None}
