"""Main FastAPI Application for Ela 360 Voice AI & Financial Ledger Service."""
import asyncio
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import settings
from app.db.session import engine
from app.db import geo_models, price_models, user_models, weather_models  # noqa: F401 — register tables with Base
from app.db.session import Base
from app.routers.auth import me_router, router as auth_router
from app.routers.bills import router as bills_router
from app.routers.geo import router as geo_router
from app.routers.prices import router as prices_router
from app.routers.transactions import router as transactions_router
from app.routers.voice import router as voice_router
from app.routers.weather import router as weather_router
from app.services.price_refresher import run_forever as price_refresh_forever

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("ela360_api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Check DB connectivity; for SQLite create tables automatically."""
    try:
        async with engine.connect() as connection:
            if connection.dialect.name == "postgresql" and settings.APP_ENV != "development":
                revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                if revision is None:
                    raise RuntimeError("Run Alembic migrations before starting FastAPI.")
            # Always create any missing tables in development (safe: checkfirst=True by default).
            await connection.run_sync(Base.metadata.create_all)
        # Start background price refresh.
        asyncio.create_task(price_refresh_forever())
        yield
    finally:
        await engine.dispose()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Production-grade Voice AI Expense Tracking & Financial Ledger API for Indian Cardamom Farmers.",
    lifespan=lifespan,
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["Health"])
async def health_check():
    """Health check endpoint for Google Cloud Run container liveness probe."""
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "environment": settings.APP_ENV,
    }


# Include v1 Routers
app.include_router(auth_router, prefix="/api/v1")
app.include_router(me_router, prefix="/api/v1")
app.include_router(voice_router, prefix="/api/v1")
app.include_router(transactions_router, prefix="/api/v1")
app.include_router(bills_router, prefix="/api/v1")
app.include_router(geo_router, prefix="/api/v1")
app.include_router(prices_router, prefix="/api/v1")
app.include_router(weather_router, prefix="/api/v1")


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception processing %s: %s", request.url.path, exc, exc_info=True)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "success": False,
            "error": "InternalServerError",
            "message": "An unexpected error occurred. Please try again or contact Ela support.",
        },
    )
