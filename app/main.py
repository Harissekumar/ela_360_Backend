"""Main FastAPI Application for Ela 360 Voice AI & Financial Ledger Service."""
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import settings
from app.db.session import engine
from app.routers.bills import router as bills_router
from app.routers.transactions import router as transactions_router
from app.routers.voice import router as voice_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("ela360_api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Check database connectivity. Alembic manages schema changes separately."""
    try:
        async with engine.connect() as connection:
            if connection.dialect.name == "postgresql":
                revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                if revision is None:
                    raise RuntimeError("Run Alembic migrations before starting FastAPI.")
            else:
                await connection.execute(text("SELECT 1"))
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
app.include_router(voice_router, prefix="/api/v1")
app.include_router(transactions_router, prefix="/api/v1")
app.include_router(bills_router, prefix="/api/v1")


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
