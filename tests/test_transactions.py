"""Integration tests for transactions, idempotency, undo window, and balance calculation."""
import uuid
from datetime import date
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.db.session import Base, engine
from app.main import app


@pytest_asyncio.fixture(autouse=True)
async def setup_test_db():
    """Use Alembic-managed PostgreSQL or bootstrap the isolated SQLite fixture."""
    if engine.dialect.name == "sqlite":
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        # pytest gives each async test a new event loop.
        await engine.dispose()


@pytest.mark.asyncio
async def test_create_transaction_idempotency_and_undo():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Use a unique farmer uid for this test
        test_uid = f"farmer_test_{uuid.uuid4().hex[:8]}"
        headers = {"Authorization": f"Bearer test_token_{test_uid}"}
        key = f"key_{uuid.uuid4()}"

        payload = {
            "idempotency_key": key,
            "amount": 1200.0,
            "category": "fertilizer",
            "activity_date": date.today().isoformat(),
            "notes": "Factamfos 50kg bag",
            "source": "voice",
        }

        # 1. Create Transaction
        res1 = await client.post("/api/v1/transactions", json=payload, headers=headers)
        assert res1.status_code == 201, res1.text
        data1 = res1.json()
        tx_id = data1["id"]
        assert data1["amount"] == 1200.0
        assert data1["category"] == "fertilizer"
        assert data1["category_label"] == "Fertilizer"
        assert data1["current_season_spent"] == 1200.0
        assert data1["status"] == "saved"

        # 2. Resubmit with IDENTICAL idempotency key (Simulate mobile network retry)
        res2 = await client.post("/api/v1/transactions", json=payload, headers=headers)
        assert res2.status_code == 201
        data2 = res2.json()
        assert data2["id"] == tx_id  # Same transaction returned
        assert data2["current_season_spent"] == 1200.0  # NOT doubled to 2400!

        # 3. Check Balance Endpoint
        balance_res = await client.get("/api/v1/transactions/balance", headers=headers)
        assert balance_res.status_code == 200
        balance_data = balance_res.json()
        assert balance_data["total_spent"] == 1200.0

        # 4. Undo the transaction
        undo_res = await client.post(f"/api/v1/transactions/{tx_id}/undo", headers=headers)
        assert undo_res.status_code == 200
        undo_data = undo_res.json()
        assert undo_data["success"] is True
        assert undo_data["status"] == "reversed"

        # 5. Verify balance after undo
        balance_res_after = await client.get("/api/v1/transactions/balance", headers=headers)
        assert balance_res_after.json()["total_spent"] == 0.0

        # 6. Undoing a second time must fail
        undo_res_repeat = await client.post(f"/api/v1/transactions/{tx_id}/undo", headers=headers)
        assert undo_res_repeat.status_code == 400


@pytest.mark.asyncio
async def test_voice_extract_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"Authorization": "Bearer test_token_farmer_1"}
        form_data = {
            "transcript_text": "3500 രൂപ ഫാക്ടംഫോസ് വളം വാങ്ങാൻ കൊടുത്തു",
            "language_hint": "ml-IN",
        }
        res = await client.post("/api/v1/voice/extract-expense", data=form_data, headers=headers)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["success"] is True
        assert len(data["items"]) == 1
        assert data["items"][0]["amount"] == 3500.0
        assert data["items"][0]["category"] == "fertilizer"
