import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from app.config import settings
from app.database import init_db, async_session
from app.models.fund import Fund
from app.api import crawler, funds, estimation, holdings, websocket, portfolio
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.estimation_engine import estimation_engine
from app.services.scheduler import start_scheduler, stop_scheduler

logging.basicConfig(
    level=getattr(logging, settings.log_level),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Starting fund-dashboard backend...")
    await init_db()

    # Load existing fund data into memory
    async with async_session() as db:
        result = await db.execute(
            select(Fund).where(Fund.is_active == True)
        )
        funds_list = result.scalars().all()
        fund_codes = [f.code for f in funds_list]

        if fund_codes:
            await holdings_service.build_index(fund_codes, db)
            await nav_service.load_latest_nav(fund_codes, db)

            # Register index funds and fund types
            for f in funds_list:
                if f.tracking_index_secid:
                    estimation_engine.register_index_fund(
                        f.code, f.tracking_index_secid, f.tracking_index_name or ""
                    )
                if f.fund_type:
                    estimation_engine.register_fund_type(f.code, f.fund_type)
                # Detect industry index for active funds
                estimation_engine.auto_detect_industry(f.code, f.name)

            logger.info("Loaded %d tracked funds (%d index funds)",
                        len(fund_codes),
                        sum(1 for f in funds_list if f.tracking_index_secid))

            # Readiness must not depend on external providers. Reuse the isolated,
            # cancellable initializer to repair missing holdings/NAV on restart.
            for code in fund_codes:
                funds._start_fund_init(code)

    start_scheduler()

    try:
        yield
    finally:
        stop_scheduler()
        await funds.shutdown_fund_initializers()
        logger.info("Backend shutdown complete")


app = FastAPI(title="Fund NAV Estimator", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API routes
app.include_router(funds.router, prefix="/api/v1")
app.include_router(estimation.router, prefix="/api/v1")
app.include_router(holdings.router, prefix="/api/v1")
app.include_router(websocket.router, prefix="/api/v1")
app.include_router(portfolio.router, prefix="/api/v1")
app.include_router(crawler.router)


@app.get("/health")
async def health():
    return {"status": "ok"}


# Serve frontend static files if available
static_dir = Path(__file__).parent.parent / "static"
if static_dir.exists():
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
