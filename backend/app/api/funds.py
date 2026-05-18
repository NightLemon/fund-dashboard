import asyncio
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import get_db, async_session
from app.models.fund import Fund
from app.schemas.fund import FundCreate, FundInfo, FundWithEstimation, FundSearchResult
from app.services.akshare_client import akshare_client
from app.services.estimation_engine import estimation_engine
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/funds", tags=["funds"])

# Cached fund list for search
_fund_list_cache: list | None = None
_fund_list_cache_time: datetime | None = None


@router.get("", response_model=list[FundWithEstimation])
async def list_funds(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Fund).where(Fund.is_active == True).order_by(Fund.added_at)
    )
    funds = result.scalars().all()

    items = []
    for f in funds:
        est = estimation_engine.get_estimation(f.code)
        items.append(FundWithEstimation(
            code=f.code,
            name=f.name,
            fund_type=f.fund_type,
            is_active=f.is_active,
            base_nav=est.base_nav if est else None,
            estimated_nav=est.estimated_nav if est else None,
            estimated_change_pct=est.estimated_change_pct if est else None,
            disclosed_stock_weight=est.disclosed_stock_weight if est else None,
            updated_at=est.timestamp if est else None,
            is_index_fund=est.is_index_fund if est else bool(f.tracking_index_secid),
            tracking_index_name=est.tracking_index_name if est else f.tracking_index_name,
        ))
    return items


async def _init_fund_data(code: str):
    """Fetch holdings and NAV for a newly added fund in background."""
    try:
        async with async_session() as db:
            # Detect index fund tracking index
            index_info = await asyncio.to_thread(akshare_client.fetch_fund_tracking_index, code)
            if not index_info:
                # Fallback: try detecting from fund name
                fund = await db.get(Fund, code)
                if fund and fund.fund_type and "指数" in fund.fund_type:
                    index_info = akshare_client.detect_index_from_name(fund.name)
            if index_info:
                fund = await db.get(Fund, code)
                if fund:
                    fund.tracking_index_secid = index_info.secid
                    fund.tracking_index_name = index_info.name
                    await db.commit()
                estimation_engine.register_index_fund(code, index_info.secid, index_info.name)
                logger.info("Fund %s tracks index %s (secid=%s)", code, index_info.name, index_info.secid)
            else:
                # Active fund: try to detect an industry index from name
                fund = await db.get(Fund, code)
                if fund:
                    if fund.fund_type:
                        estimation_engine.register_fund_type(code, fund.fund_type)
                    estimation_engine.auto_detect_industry(code, fund.name)

            await holdings_service.refresh_holdings(code, db)
            await nav_service.fetch_and_store_daily_nav([code], db)

        # Refresh prices only for this fund's holdings (smaller request, more reliable)
        fund_stocks = {h.stock_code for h in holdings_service.holdings_index.get(code, [])}
        if fund_stocks:
            await price_service.refresh_prices(fund_stocks)

        # Refresh index prices if needed
        index_secids = estimation_engine.get_needed_index_secids()
        if index_secids:
            await price_service.refresh_index_prices(index_secids)

        estimation_engine.estimate_all()

        logger.info("Background init complete for fund %s", code)
    except Exception:
        logger.exception("Background init failed for fund %s", code)


@router.post("", response_model=FundInfo)
async def add_fund(body: FundCreate, db: AsyncSession = Depends(get_db)):
    code = body.code.strip()

    # Check if already tracked
    existing = await db.get(Fund, code)
    if existing:
        if existing.is_active:
            raise HTTPException(400, f"Fund {code} is already tracked")
        existing.is_active = True
        await db.commit()
        asyncio.create_task(_init_fund_data(code))
        return FundInfo(code=existing.code, name=existing.name, fund_type=existing.fund_type)

    # Use the cached fund list from search (already loaded)
    global _fund_list_cache, _fund_list_cache_time
    if _fund_list_cache:
        info = next((f for f in _fund_list_cache if f.code == code), None)
    else:
        fund_list = await asyncio.to_thread(akshare_client.fetch_fund_list)
        _fund_list_cache = fund_list
        _fund_list_cache_time = datetime.now()
        info = next((f for f in fund_list if f.code == code), None)

    if info is None:
        raise HTTPException(404, f"Fund {code} not found")

    fund = Fund(code=code, name=info.name, fund_type=info.fund_type)
    db.add(fund)
    await db.commit()

    # Fetch holdings and NAV in background - don't block the response
    asyncio.create_task(_init_fund_data(code))

    return FundInfo(code=fund.code, name=fund.name, fund_type=fund.fund_type)


@router.delete("/{code}")
async def remove_fund(code: str, db: AsyncSession = Depends(get_db)):
    fund = await db.get(Fund, code)
    if not fund:
        raise HTTPException(404, f"Fund {code} not found")
    fund.is_active = False
    await db.commit()
    # Clean from in-memory
    holdings_service.holdings_index.pop(code, None)
    holdings_service.holdings_quarter.pop(code, None)
    estimation_engine._estimations.pop(code, None)
    estimation_engine.unregister_index_fund(code)
    estimation_engine._fund_types.pop(code, None)
    estimation_engine._industry_indices.pop(code, None)
    nav_service._latest_nav.pop(code, None)
    return {"ok": True}


@router.get("/search", response_model=list[FundSearchResult])
async def search_funds(q: str):
    global _fund_list_cache, _fund_list_cache_time
    now = datetime.now()
    if _fund_list_cache is None or _fund_list_cache_time is None or (now - _fund_list_cache_time).total_seconds() > 3600:
        _fund_list_cache = await asyncio.to_thread(akshare_client.fetch_fund_list)
        _fund_list_cache_time = now

    q = q.strip().lower()
    results = [
        FundSearchResult(code=f.code, name=f.name, fund_type=f.fund_type)
        for f in _fund_list_cache
        if q in f.code.lower() or q in f.name.lower()
    ]
    return results[:20]
