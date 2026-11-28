from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from backend.auth import demo_business_id
from backend.config import Settings, get_settings


@pytest.mark.asyncio
async def test_demo_token_is_required_and_selects_only_the_demo_business():
    settings = get_settings()

    with pytest.raises(HTTPException) as missing:
        await demo_business_id(None)
    assert missing.value.status_code == 401

    with pytest.raises(HTTPException) as invalid:
        await demo_business_id(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="not-the-demo-token")
        )
    assert invalid.value.status_code == 401

    authorized_business = await demo_business_id(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=settings.demo_token)
    )
    assert authorized_business == UUID("6ce80e93-396b-4c8b-9b82-ae2d40408151")


def test_production_mode_rejects_placeholder_credentials():
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            demo_token="local-demo-token-change-before-use",
            database_url=(
                "postgresql+asyncpg://easy_company:local_only_change_me@localhost/easy_company"
            ),
        )
