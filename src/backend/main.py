from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy import select, text

from backend.api import router
from backend.config import get_settings
from backend.database import SessionFactory, engine
from backend.models import Business


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.redis = redis
    try:
        await redis.ping()
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        async with SessionFactory.begin() as session:
            business = await session.scalar(
                select(Business).where(Business.id == settings.demo_business_id)
            )
            if business is None:
                session.add(
                    Business(
                        id=settings.demo_business_id,
                        name=settings.demo_business_name,
                    )
                )
        settings.pdf_storage_path.mkdir(parents=True, exist_ok=True)
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


app = FastAPI(
    title="Easy Company API",
    description="Local-development API for Easy Company worker, work, payroll, and statements.",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(router)


@app.get("/health/live", tags=["health"])
async def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/ready", tags=["health"])
async def readiness(request: Request) -> dict[str, str]:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    await request.app.state.redis.ping()
    return {"status": "ready"}
