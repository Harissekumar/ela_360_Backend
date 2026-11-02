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
    
    # Database Settings (Default local SQLite for development; PostgreSQL asyncpg in production)
    DATABASE_URL: str = "sqlite+aiosqlite:///./financial_ledger.db"
    
    # Firebase Authentication
    FIREBASE_PROJECT_ID: Optional[str] = None
    FIREBASE_CREDENTIALS_PATH: Optional[str] = None
    
    # CORS & Security
    CORS_ORIGINS: List[str] = ["*"]
    
    # Business Logic Rules
    UNDO_WINDOW_MINUTES: int = 10
    MAX_RECORDING_DURATION_SECONDS: int = 60

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings()
