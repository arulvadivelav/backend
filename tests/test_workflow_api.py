from collections.abc import AsyncIterator
from fnmatch import fnmatch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api import redis_from_request, router
from backend.auth import demo_business_id
from backend.config import get_settings
from backend.database import get_db
from backend.models import Base, Business, Worker

BUSINESS_ID = UUID("6ce80e93-396b-4c8b-9b82-ae2d40408151")


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int) -> None:
        self.values[key] = value

    async def scan_iter(self, match: str) -> AsyncIterator[str]:
        for key in list(self.values):
            if fnmatch(key, match):
                yield key

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self.values.pop(key, None)


@pytest.mark.asyncio
async def test_work_payments_tenant_scope_and_statement_pdf(tmp_path, monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with session_factory.begin() as session:
        session.add(Business(id=BUSINESS_ID, name="Test Company"))

    redis = MemoryRedis()
    app = FastAPI()
    app.include_router(router)

    async def use_test_business() -> UUID:
        return BUSINESS_ID

    async def use_test_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[demo_business_id] = use_test_business
    app.dependency_overrides[get_db] = use_test_db
    app.dependency_overrides[redis_from_request] = lambda: redis
    settings = get_settings()
    monkeypatch.setattr(settings, "pdf_storage_path", tmp_path)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        place_response = await client.post(
            "/api/v1/master-data/places",
            json={"name": "North Field"},
        )
        work_type_response = await client.post(
            "/api/v1/master-data/work-types",
            json={"name": "Harvesting"},
        )
        assert place_response.status_code == 201
        assert work_type_response.status_code == 201
        place_id = place_response.json()["id"]
        work_type_id = work_type_response.json()["id"]

        worker_response = await client.post(
            "/api/v1/workers",
            json={
                "name": "Arun Kumar",
                "joined_on": "2025-01-15",
                "salary_type": "daily",
                "default_rate": "100.00",
                "work_type_id": work_type_id,
            },
        )
        assert worker_response.status_code == 201
        worker_id = worker_response.json()["id"]
        worker_list = await client.get("/api/v1/workers")
        assert worker_list.json()[0]["joined_on"] == "2025-01-15"

        rate_response = await client.post(
            "/api/v1/salary-rates",
            json={
                "work_type_id": work_type_id,
                "salary_type": "daily",
                "rate": "125.00",
                "effective_from": "2025-01-01",
            },
        )
        assert rate_response.status_code == 201
        rate_list = await client.get("/api/v1/salary-rates")
        assert rate_list.json()[0]["rate"] == "125.00"
        duplicate_rate = await client.post(
            "/api/v1/salary-rates",
            json={
                "work_type_id": work_type_id,
                "salary_type": "daily",
                "rate": "130.00",
                "effective_from": "2025-01-01",
            },
        )
        assert duplicate_rate.status_code == 409

        work_response = await client.post(
            "/api/v1/work",
            json={
                "work_date": "2025-02-01",
                "place_id": place_id,
                "entries": [
                    {
                        "worker_id": worker_id,
                        "method": "daily",
                        "units": "1",
                    }
                ],
            },
        )
        assert work_response.status_code == 201
        assert work_response.json()["entries"][0]["rate"] == "125.00"
        profile_response = await client.get(f"/api/v1/workers/{worker_id}")
        assert profile_response.json()["pending"] == "125.00"

        payment = {
            "worker_id": worker_id,
            "place_id": place_id,
            "amount": "200.00",
            "payment_date": "2025-02-02",
            "mode": "cash",
        }
        confirmation = await client.post("/api/v1/payments", json=payment)
        assert confirmation.status_code == 409
        payment["overpayment_confirmed"] = True
        payment_response = await client.post("/api/v1/payments", json=payment)
        assert payment_response.status_code == 201
        assert payment_response.json()["place_id"] == place_id
        assert payment_response.json()["pending_after_payment"] == "-75.00"

        reversal = await client.post(
            f"/api/v1/payments/{payment_response.json()['id']}/reverse",
            params={"reason": "Entered in error"},
        )
        assert reversal.status_code == 201
        repeated_reversal = await client.post(
            f"/api/v1/payments/{payment_response.json()['id']}/reverse",
            params={"reason": "Duplicate reversal"},
        )
        assert repeated_reversal.status_code == 409
        advance_response = await client.post(
            "/api/v1/advances",
            json={
                "worker_id": worker_id,
                "place_id": place_id,
                "amount": "100.00",
                "advance_date": "2025-02-03",
                "note": "Advance",
            },
        )
        assert advance_response.status_code == 201
        assert advance_response.json()["place_id"] == place_id
        place_payments = await client.get("/api/v1/payments", params={"worker_id": worker_id})
        assert place_payments.json()[0]["place"] == "North Field"
        place_advances = await client.get("/api/v1/advances", params={"worker_id": worker_id})
        assert place_advances.json()[0]["place"] == "North Field"
        refreshed_profile = await client.get(f"/api/v1/workers/{worker_id}")
        assert refreshed_profile.json()["pending"] == "25.00"

        statement_response = await client.post(
            "/api/v1/statements/generate",
            json={
                "from_date": "2025-02-01",
                "to_date": "2025-02-28",
                "format": "detailed",
            },
        )
        assert statement_response.status_code == 201
        download_response = await client.get(statement_response.json()["download_url"])
        assert download_response.status_code == 200
        assert download_response.content.startswith(b"%PDF-")

        uploaded_statement = await client.post(
            "/api/v1/statements/upload",
            data={"from_date": "2025-02-01", "to_date": "2025-02-28"},
            files={"file": ("mobile-export.pdf", b"%PDF-1.7\nmobile export", "application/pdf")},
        )
        assert uploaded_statement.status_code == 201
        uploaded_download = await client.get(uploaded_statement.json()["download_url"])
        assert uploaded_download.content == b"%PDF-1.7\nmobile export"

        async with session_factory() as session:
            foreign_business_id = uuid4()
            foreign_worker = Worker(
                business_id=foreign_business_id,
                name="Other Business Worker",
                salary_type="daily",
                default_rate=100,
                status="active",
            )
            session.add(Business(id=foreign_business_id, name="Other Business"))
            session.add(foreign_worker)
            await session.commit()
            foreign_worker_id = foreign_worker.id

        foreign_response = await client.get(f"/api/v1/workers/{foreign_worker_id}")
        assert foreign_response.status_code == 404

    await engine.dispose()
