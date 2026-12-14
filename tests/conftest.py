"""Select an isolated database before application modules import settings."""

import os

from sqlalchemy.engine import make_url


test_database_url = os.environ.get("ELA360_TEST_DATABASE_URL")
if test_database_url:
    test_database = make_url(test_database_url)
    if (
        test_database.drivername != "postgresql+asyncpg"
        or test_database.database != "ela360_test_db"
        or test_database.host not in {"127.0.0.1", "localhost"}
    ):
        raise RuntimeError("Integration tests require the dedicated local ela360_test_db.")
    os.environ["DATABASE_URL"] = test_database_url
else:
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

os.environ["APP_ENV"] = "development"
os.environ["GEMINI_API_KEY"] = ""
os.environ["CLAUDE_API_KEY"] = ""
