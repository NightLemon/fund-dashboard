import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.common import FundCodePath, SafeValidationRoute, fund_lock, require_active_fund
from app.database import get_db, async_session
from app.models.fund import Fund, UserPosition
from app.schemas.fund import FundCreate, FundInfo, FundWithEstimation, FundSearchResult
from app.services.akshare_client import akshare_client
from app.services.estimation_engine import estimation_engine
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/funds", tags=["funds"], route_class=SafeValidationRoute)

# Cached fund list for search
_fund_list_cache: list[FundSearchResult] | None = None
_fund_list_cache_time: datetime | None = None
_fund_list_lock = asyncio.Lock()
_init_tasks: dict[str, asyncio.Task] = {}
_init_owners: dict[str, asyncio.Task] = {}
_init_stages: dict[str, object] = {}
_init_pauses: dict[str, asyncio.Event] = {}


@asynccontextmanager
async def _pause_fund_init_stages(code: str):
    """Serialize add/remove for one code; never hold fund_lock while joining."""
    while (paused := _init_pauses.get(code)) is not None:
        await paused.wait()
    resumed = asyncio.Event()
    _init_pauses[code] = resumed
    try:
        yield
    finally:
        _init_pauses.pop(code, None)
        resumed.set()


@asynccontextmanager
async def _fund_init_stage(code: str):
    """Share the manual/scheduler lock for one stage, not the whole init."""
    while True:
        if (paused := _init_pauses.get(code)) is not None:
            await paused.wait()
            continue
        async with fund_lock(code):
            # A deletion may have paused stages while this task awaited the lock.
            if code in _init_pauses:
                continue
            token = object()
            _init_stages[code] = token
            try:
                yield
            finally:
                _init_stages.pop(code, None)
            return


async def _get_fund_list() -> list[FundSearchResult]:
    """Share TTL and failure semantics between search and add; publish atomically."""
    global _fund_list_cache, _fund_list_cache_time
    async with _fund_list_lock:
        if (
            _fund_list_cache
            and _fund_list_cache_time is not None
            and 0 <= (datetime.now() - _fund_list_cache_time).total_seconds() < 3600
        ):
            return _fund_list_cache
        try:
            records = await asyncio.to_thread(akshare_client.fetch_fund_list)
            if not isinstance(records, list) or not records:
                raise ValueError("Empty or invalid upstream fund list")
            validated = [
                FundSearchResult.model_validate(record, from_attributes=True)
                for record in records
            ]
            if any(not record.name.strip() for record in validated):
                raise ValueError("Upstream fund list contains an empty name")
        except Exception as exc:
            # A failed refresh must neither erase a usable cache nor extend its TTL.
            logger.warning("Fund list refresh failed: %s", exc)
            raise HTTPException(503, "Fund list is temporarily unavailable; please retry") from exc
        _fund_list_cache = validated
        _fund_list_cache_time = datetime.now()
        return validated


def _clear_fund_memory(code: str) -> None:
    holdings_service.holdings_index.pop(code, None)
    holdings_service.holdings_quarter.pop(code, None)
    estimation_engine._estimations.pop(code, None)
    estimation_engine.unregister_index_fund(code)
    estimation_engine._fund_types.pop(code, None)
    estimation_engine._industry_indices.pop(code, None)
    nav_service.clear_fund(code)


def _finish_fund_init(code: str, task: asyncio.Task) -> None:
    # A completed/cancelled generation must not unhide a newer initialization.
    if _init_owners.get(code) is task:
        _init_owners.pop(code, None)
        estimation_engine.end_initialization(code)


async def _cancel_fund_init(code: str) -> None:
    task = _init_tasks.get(code) or _init_owners.get(code)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if _init_tasks.get(code) is task:
            _init_tasks.pop(code, None)
        _finish_fund_init(code, task)


async def shutdown_fund_initializers() -> None:
    """Call from application shutdown before disposing DB/services."""
    tasks = set(_init_tasks.values()) | set(_init_owners.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    for code, task in list(_init_owners.items()):
        if task in tasks:
            _finish_fund_init(code, task)
    for code, task in list(_init_tasks.items()):
        if task in tasks:
            _init_tasks.pop(code, None)


def _start_fund_init(code: str) -> None:
    previous = _init_owners.get(code)
    if previous is not None and not previous.done():
        return
    # Hide cached and partial models synchronously, before create_task can run.
    estimation_engine.begin_initialization(code)
    task = asyncio.create_task(_init_fund_data(code), name=f"init-fund-{code}")
    _init_tasks[code] = task
    _init_owners[code] = task

    def done(finished: asyncio.Task) -> None:
        try:
            if _init_tasks.get(code) is finished:
                _init_tasks.pop(code, None)
        finally:
            # Also covers cancellation before the coroutine's first instruction.
            _finish_fund_init(code, finished)

    task.add_done_callback(done)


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
            method=est.method if est else None,
            input_run_ids=est.input_run_ids if est else [],
            as_of=est.timestamp if est else None,
            coverage_pct=est.disclosed_stock_weight if est else None,
            quality_flags=est.quality_flags if est else [],
        ))
    return items


async def _init_fund_data(code: str):
    """Isolate each refresh and transaction; cancellation must propagate."""
    task = asyncio.current_task()
    assert task is not None
    owner = _init_owners.get(code)
    if owner is not task:
        if owner is not None and not owner.done():
            return
        # Direct callers (including tests) need the same publication barrier.
        estimation_engine.begin_initialization(code)
        _init_owners[code] = task

    async def still_active() -> bool:
        async with async_session() as db:
            fund = await db.get(Fund, code)
            if fund is not None and fund.is_active:
                return True
        _clear_fund_memory(code)
        return False

    async def metadata() -> None:
        try:
            index_info = await asyncio.wait_for(
                asyncio.to_thread(akshare_client.fetch_fund_tracking_index, code), timeout=15,
            )
        except Exception:
            logger.exception("Tracking-index lookup failed for %s; using name fallback", code)
            index_info = None
        async with async_session() as db:
            fund = await require_active_fund(code, db)
            if not index_info and fund.fund_type and "指数" in fund.fund_type:
                index_info = akshare_client.detect_index_from_name(fund.name)
            if index_info:
                fund.tracking_index_secid = index_info.secid
                fund.tracking_index_name = index_info.name
                await db.commit()
                await require_active_fund(code, db)
                estimation_engine.register_index_fund(code, index_info.secid, index_info.name)
            if fund.fund_type:
                estimation_engine.register_fund_type(code, fund.fund_type)
            estimation_engine.auto_detect_industry(code, fund.name)

    async def holdings() -> None:
        async with async_session() as db:
            await require_active_fund(code, db)
            await holdings_service.refresh_holdings(code, db)

    async def nav() -> None:
        async with async_session() as db:
            await require_active_fund(code, db)
            await nav_service.fetch_and_store_daily_nav([code], db)

    async def stock_prices() -> None:
        fund_stocks = {h.stock_code for h in holdings_service.holdings_index.get(code, [])}
        if fund_stocks:
            await price_service.refresh_prices(fund_stocks)

    async def index_prices() -> None:
        index_secids = estimation_engine.get_needed_index_secids()
        if index_secids:
            await price_service.refresh_index_prices(index_secids)

    try:
        for name, refresh in (
            ("metadata", metadata), ("holdings", holdings), ("NAV", nav),
            ("stock prices", stock_prices), ("index prices", index_prices),
        ):
            async with _fund_init_stage(code):
                if not await still_active():
                    return
                try:
                    await refresh()
                except Exception:
                    logger.exception("Background %s refresh failed for %s", name, code)
        async with _fund_init_stage(code):
            if not await still_active():
                return
            # Release the publication barrier before computing the finished model,
            # without yielding to a concurrent deletion between these operations.
            _finish_fund_init(code, task)
            estimation_engine.estimate_all()
        logger.info("Background init complete for fund %s", code)
    except Exception:
        logger.exception("Background init failed for fund %s", code)
    finally:
        # No fund_lock acquisition here: cancellation/join must remain lock-free.
        _finish_fund_init(code, task)


@router.post("", response_model=FundInfo)
async def add_fund(body: FundCreate, db: AsyncSession = Depends(get_db)):
    code = body.code
    async with _pause_fund_init_stages(code):
        existing = await db.get(Fund, code, populate_existing=True)
        if existing is not None and existing.is_active:
            raise HTTPException(400, f"Fund {code} is already tracked")
        await db.rollback()
        await _cancel_fund_init(code)
        async with fund_lock(code):
            existing = await db.get(Fund, code, populate_existing=True)
            if existing is not None and existing.is_active:
                raise HTTPException(400, f"Fund {code} is already tracked")
            if existing is not None:
                existing.is_active = True
                fund = existing
            else:
                fund_list = await _get_fund_list()
                info = next((f for f in fund_list if f.code == code), None)
                if info is None:
                    raise HTTPException(404, f"Fund {code} not found")
                fund = Fund(code=code, name=info.name, fund_type=info.fund_type)
                db.add(fund)
            await db.commit()
            _start_fund_init(code)
            return FundInfo(code=fund.code, name=fund.name, fund_type=fund.fund_type)


def _check_removable(code: str, fund: Fund | None, position: int | None) -> None:
    if fund is None or not fund.is_active:
        raise HTTPException(404, f"Fund {code} is not tracked")
    if position is not None:
        raise HTTPException(409, "Fund has a position; delete the position first before removing the fund")


async def _removal_preflight(code: str, db: AsyncSession) -> None:
    """Caller pauses new stages. Check positions before cancelling any task."""
    stage = _init_stages.get(code)
    if stage is not None:
        # The initializer already owns fund_lock and cannot mutate positions.
        # Borrow that protection for a read-only check instead of waiting behind
        # an upstream/Event wait that only cancellation can release. The unique
        # stage token must still match after BOTH reads; otherwise take the lock.
        fund = await db.get(Fund, code, populate_existing=True)
        position = await db.scalar(select(UserPosition.id).where(UserPosition.fund_code == code))
        if _init_stages.get(code) is stage:
            _check_removable(code, fund, position)
            return
        await db.rollback()

    # Pausing is essential: an initializer queued for fund_lock cannot start a
    # new blocking stage ahead of this acquisition. Other writers use this lock.
    async with fund_lock(code):
        fund = await require_active_fund(code, db)
        position = await db.scalar(select(UserPosition.id).where(UserPosition.fund_code == code))
        _check_removable(code, fund, position)


@router.delete("/{code}")
async def remove_fund(code: FundCodePath, db: AsyncSession = Depends(get_db)):
    async with _pause_fund_init_stages(code):
        await _removal_preflight(code, db)
        await db.rollback()
        # Cancel and join BEFORE clearing caches. to_thread fetches may complete,
        # but their cancelled coroutine cannot publish holdings/NAV afterwards.
        # Never join while holding fund_lock; cancellation may unwind a stage.
        await _cancel_fund_init(code)
        async with fund_lock(code):
            fund = await require_active_fund(code, db)
            position = await db.scalar(select(UserPosition.id).where(UserPosition.fund_code == code))
            _check_removable(code, fund, position)
            fund.is_active = False
            await db.commit()
            _clear_fund_memory(code)
            return {"ok": True}


@router.get("/search", response_model=list[FundSearchResult])
async def search_funds(q: str = Query(min_length=1, max_length=100)):
    q = q.strip().lower()
    if not q:
        raise HTTPException(422, "Search query must not be blank")
    fund_list = await _get_fund_list()
    results = [
        FundSearchResult(code=f.code, name=f.name, fund_type=f.fund_type)
        for f in fund_list
        if q in f.code.lower() or q in f.name.lower()
    ]
    return results[:20]
