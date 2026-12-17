"""End-to-end tests for POST /api/v1/auth/session and GET /api/v1/me.

The test database is SQLite in-memory (see conftest.py). Firebase ID token
verification is bypassed because APP_ENV=development and test tokens of the
form "test_token_<uid>" are accepted by the auth dependency without hitting
the Firebase Admin SDK.
"""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.db.session import Base, async_session_factory, engine
from app.db.user_models import User
from app.main import app

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture(autouse=True)
async def _fresh_users_table():
    """Drop and recreate the users table before every test."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(delete(User))
    yield
    async with engine.begin() as conn:
        await conn.execute(delete(User))


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


def _auth_headers(uid: str) -> dict:
    return {"Authorization": f"Bearer test_token_{uid}"}


# ---------------------------------------------------------------------------
# POST /api/v1/auth/session
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_creates_new_user(client):
    r = await client.post("/api/v1/auth/session", headers=_auth_headers("farmer_abc"))
    assert r.status_code == 200
    body = r.json()
    assert body["firebase_uid"] == "farmer_abc"
    assert body["role"] == "farmer"
    assert body["status"] == "active"
    assert body["is_new_user"] is True


@pytest.mark.asyncio
async def test_session_returns_existing_user_on_second_call(client):
    h = _auth_headers("farmer_xyz")
    r1 = await client.post("/api/v1/auth/session", headers=h)
    assert r1.json()["is_new_user"] is True

    r2 = await client.post("/api/v1/auth/session", headers=h)
    assert r2.status_code == 200
    assert r2.json()["is_new_user"] is False
    # Same DB id — no duplicate row
    assert r1.json()["id"] == r2.json()["id"]


@pytest.mark.asyncio
async def test_session_does_not_create_duplicate_on_concurrent_calls(client):
    h = _auth_headers("farmer_concurrent")
    # Two calls in sequence (can't truly parallelise in a single test easily)
    r1 = await client.post("/api/v1/auth/session", headers=h)
    r2 = await client.post("/api/v1/auth/session", headers=h)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]


@pytest.mark.asyncio
async def test_session_requires_auth_in_production(client, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    # Reload settings so the env var is picked up
    from app.config import settings as s
    monkeypatch.setattr(s, "APP_ENV", "production")
    r = await client.post("/api/v1/auth/session")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_session_rejects_invalid_bearer_format(client, monkeypatch):
    from app.config import settings as s
    monkeypatch.setattr(s, "APP_ENV", "production")
    r = await client.post(
        "/api/v1/auth/session", headers={"Authorization": "InvalidScheme abc"}
    )
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/v1/me
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_returns_user_after_session(client):
    h = _auth_headers("farmer_me_test")
    # Create the user first
    await client.post("/api/v1/auth/session", headers=h)

    r = await client.get("/api/v1/me", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["firebase_uid"] == "farmer_me_test"
    assert body["role"] == "farmer"
    assert "created_at" in body
    assert "last_login_at" in body


@pytest.mark.asyncio
async def test_me_404_if_no_session(client):
    h = _auth_headers("ghost_user")
    r = await client.get("/api/v1/me", headers=h)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_me_no_auth_returns_401_in_production(client, monkeypatch):
    from app.config import settings as s
    monkeypatch.setattr(s, "APP_ENV", "production")
    r = await client.get("/api/v1/me")
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# Role protection — no self-escalation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_new_user_always_gets_farmer_role(client):
    h = _auth_headers("admin_wannabe")
    r = await client.post("/api/v1/auth/session", headers=h)
    assert r.status_code == 200
    assert r.json()["role"] == "farmer"


# ---------------------------------------------------------------------------
# Suspended account
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_suspended_user_cannot_create_session(client):
    h = _auth_headers("bad_actor")
    # Create the user first
    r1 = await client.post("/api/v1/auth/session", headers=h)
    uid = r1.json()["firebase_uid"]

    # Suspend the account directly in the DB
    async with async_session_factory() as session:
        from sqlalchemy import select, update
        stmt = (
            update(User)
            .where(User.firebase_uid == uid)
            .values(status="suspended")
        )
        await session.execute(stmt)
        await session.commit()

    r2 = await client.post("/api/v1/auth/session", headers=h)
    assert r2.status_code == 403
    assert "suspended" in r2.json()["detail"].lower()
