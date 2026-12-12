import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.database import init_db, AsyncSessionLocal
from app.routers import (
    ipo_router,
    allotment_router,
    scraper_router,
    auth_router,
    telegram_router,
    scoring_router,
    applications_router,
)
from app.services.scheduler import start_scheduler, stop_scheduler
from app.services.scraper_service import ScraperService
from app.auth import limiter
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup sequence
    logger.info("Initializing database...")
    await init_db()

    # Seed baseline market data if database is fresh
    try:
        async with AsyncSessionLocal() as session:
            count = await ScraperService.seed_market_data(session)
            if count > 0:
                logger.info(f"Seeded {count} IPO records on initial startup.")
    except Exception as exc:
        logger.warning(f"Initial market seeding check: {exc}")

    # Start background scraper scheduler
    start_scheduler()

    # If database has no live/upcoming non-seed IPOs (e.g. fresh Render deployment), trigger non-blocking initial scrape
    try:
        import asyncio
        from sqlalchemy import select, func
        from app.models.ipo import IPO, IPOStatus
        from app.services.scheduler import (
            scheduled_chittorgarh_live_sync,
            scheduled_chittorgarh_daily_sync,
            scheduled_market_sync,
            scheduled_ipo_status_correction,
        )

        async with AsyncSessionLocal() as session:
            non_seed_count = (await session.execute(select(func.count(IPO.id)).where(IPO.is_seed.is_(False)))).scalar() or 0
            stale_allotment_id = (
                await session.execute(
                    select(IPO.id)
                    .where(IPO.source == "chittorgarh_allotment", IPO.status == IPOStatus.UPCOMING)
                    .limit(1)
                )
            ).scalar_one_or_none()

        if non_seed_count == 0:
            async def _initial_bootstrap_sync():
                logger.info("Fresh database detected (0 non-seed IPOs). Running initial background scrape...")
                await scheduled_chittorgarh_live_sync()
                await scheduled_market_sync()
                await scheduled_chittorgarh_daily_sync()
                await scheduled_market_sync()
            asyncio.create_task(_initial_bootstrap_sync())
        elif stale_allotment_id is not None:
            async def _reconcile_allotment_statuses():
                logger.info("Reconciling legacy chittorgarh_allotment statuses and dates...")
                try:
                    from app.services.chittorgarh_scraper import sync_chittorgarh_allotment_reports
                    async with AsyncSessionLocal() as s:
                        await sync_chittorgarh_allotment_reports(s)
                except Exception as exc:
                    logger.warning(f"Allotment date backfill notice: {exc}")
                await scheduled_ipo_status_correction()
            asyncio.create_task(_reconcile_allotment_statuses())
    except Exception as exc:
        logger.warning(f"Initial live scrape bootstrap check skipped: {exc}")

    yield

    # Shutdown sequence
    logger.info("Shutting down background scheduler...")
    stop_scheduler()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="End-to-end backend service for tracking IPO master data, subscription metrics, Grey Market Premium (GMP), AI-driven Apply/Avoid suggestions, and Link Intime allotment status.",
    lifespan=lifespan
)

# Attach SlowAPI Rate Limiter
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# CORS setup
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_origin_regex=r"https://.*\.onrender\.com",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount API Routers
app.include_router(auth_router, prefix=settings.API_V1_PREFIX)
app.include_router(ipo_router, prefix=settings.API_V1_PREFIX)
app.include_router(allotment_router, prefix=settings.API_V1_PREFIX)
app.include_router(scraper_router, prefix=settings.API_V1_PREFIX)
app.include_router(telegram_router, prefix=settings.API_V1_PREFIX)
app.include_router(scoring_router, prefix=settings.API_V1_PREFIX)
app.include_router(applications_router, prefix=settings.API_V1_PREFIX)


from pathlib import Path
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", response_class=HTMLResponse, tags=["Dashboard"])
async def dashboard():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return HTMLResponse(
            content=index_file.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
        )
    return HTMLResponse("<h1>IPO Pulse Service Online</h1><p><a href='/docs'>View API Docs</a></p>")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="8" fill="#10b981"/>'
        '<path d="M8 22l5-5 4 4 7-9" stroke="white" stroke-width="2.5" '
        'fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/health", tags=["Health"])
async def health_check():
    return {
        "status": "healthy",
        "service": settings.APP_NAME
    }
