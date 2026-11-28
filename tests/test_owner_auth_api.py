from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api import router
from backend.database import get_db
from backend.models import Base


@pytest.mark.asyncio
async def test_owner_registration_login_and_profile_are_business_scoped():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    app = FastAPI()
    app.include_router(router)

    async def use_test_db() -> AsyncIterator:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = use_test_db
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        registration = await client.post(
            "/api/v1/auth/register",
            json={
                "owner_name": "Asha Owner",
                "email": "ASHA@example.com",
                "password": "a-strong-password",
                "company_name": "Asha Farms",
                "company_phone": "555-0101",
                "company_address": "North Road",
            },
        )
        assert registration.status_code == 201
        registered = registration.json()
        assert registered["owner"]["email"] == "asha@example.com"
        assert registered["company"]["name"] == "Asha Farms"

        duplicate = await client.post(
            "/api/v1/auth/register",
            json={
                "owner_name": "Another Owner",
                "email": "asha@example.com",
                "password": "another-strong-password",
                "company_name": "Other Farm",
            },
        )
        assert duplicate.status_code == 409

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "asha@example.com", "password": "a-strong-password"},
        )
        assert login.status_code == 200
        token = login.json()["access_token"]
        profile = await client.get(
            "/api/v1/owner/profile",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert profile.status_code == 200
        assert profile.json()["owner"]["name"] == "Asha Owner"
        assert profile.json()["company"]["phone"] == "555-0101"

        invalid_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "asha@example.com", "password": "wrong-password"},
        )
        assert invalid_login.status_code == 401

    await engine.dispose()
