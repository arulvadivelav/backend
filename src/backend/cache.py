import hashlib
import json
from typing import Any
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from redis.asyncio import Redis

from backend.config import get_settings


def cache_key(business_id: UUID, resource: str, filters: dict[str, Any]) -> str:
    serialized = json.dumps(filters, sort_keys=True, default=str, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"easy-company:v1:{business_id}:{resource}:{digest}"


async def get_cached(redis: Redis, key: str) -> Any | None:
    value = await redis.get(key)
    return json.loads(value) if value is not None else None


async def set_cached(redis: Redis, key: str, value: Any) -> None:
    ttl = get_settings().cache_ttl_seconds
    encoded = json.dumps(jsonable_encoder(value), separators=(",", ":"))
    await redis.set(key, encoded, ex=ttl)


async def invalidate_business_cache(redis: Redis, business_id: UUID) -> None:
    keys = [key async for key in redis.scan_iter(match=f"easy-company:v1:{business_id}:*")]
    if keys:
        await redis.delete(*keys)
