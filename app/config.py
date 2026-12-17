"""Configuration settings for Ela 360 Voice AI Backend."""
from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_ENV: str = "development"
    PROJECT_NAME: str = "Ela 360 Voice AI API"
    VERSION: str = "1.0.0"

    # Google Cloud & AI Settings
    GCP_PROJECT_ID: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-1.5-flash"
    # Model for Scan a Bill (photo reading); falls back to GEMINI_MODEL.
    GEMINI_BILL_MODEL: Optional[str] = None
    # Tried once when the main bill model is busy (503/429) or cut off.
    GEMINI_BILL_FALLBACK_MODEL: Optional[str] = "gemini-3.5-flash-lite"
    # Thinking depth for bill reading: off / minimal / low / medium / high.
    GEMINI_BILL_THINKING: str = "low"
    GEMINI_BILL_MAX_OUTPUT_TOKENS: int = 8192
    # Seconds to wait for one Gemini answer before retrying / falling back.
    GEMINI_BILL_TIMEOUT_SECONDS: float = 50
    # Claude reads the bill when Gemini is busy or does not answer (same
    # prompt and extract_farm_bill tool). Leave the key empty to turn off.
    CLAUDE_API_KEY: Optional[str] = None
    CLAUDE_BILL_MODEL: str = "claude-haiku-5-5"
    CLAUDE_BILL_TIMEOUT_SECONDS: float = 60
    
    # Local credentials come from the ignored .env file.
    DATABASE_URL: str = "postgresql+asyncpg://ela360_app@127.0.0.1:5432/ela360_db"
    
    # Firebase Authentication
    FIREBASE_PROJECT_ID: Optional[str] = None
    FIREBASE_CREDENTIALS_PATH: Optional[str] = None
    
    # CORS & Security
    CORS_ORIGINS: List[str] = ["*"]
    
    # Auction prices
    PRICE_REFRESH_MINUTES: int = 120  # 0 = off (use Cloud Scheduler in production)

    # Weather & Geo
    GOOGLE_WEATHER_API_KEY: Optional[str] = None
    GOOGLE_MAPS_API_KEY: Optional[str] = None
    WEATHER_CACHE_MINUTES: int = 60   # re-fetch from Google after this many minutes

    # Business Logic Rules
    UNDO_WINDOW_MINUTES: int = 10
    MAX_RECORDING_DURATION_SECONDS: int = 60

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings()
