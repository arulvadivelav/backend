import io
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from redis.asyncio import Redis
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import demo_business_id, hash_password, issue_owner_token, verify_password
from backend.cache import (
    cache_key,
    get_cached,
    invalidate_business_cache,
    set_cached,
)
from backend.config import get_settings
from backend.database import get_db
from backend.models import (
    Advance,
    AuditLog,
    Business,
    DailyWork,
    Expense,
    Owner,
    SalaryAdjustment,
    SalaryPayment,
    SalaryRate,
    StatementDocument,
    WorkEntry,
    Worker,
    WorkPlace,
    WorkType,
)
from backend.schemas import (
    AdjustmentCreate,
    AdvanceCreate,
    ExpenseCreate,
    MasterDataCreate,
    OwnerLogin,
    OwnerRegister,
    PaymentCreate,
    SalaryRateCreate,
    StatementFilter,
    WorkCreate,
    WorkerCreate,
    WorkerStatusUpdate,
)
from backend.services import (
    adjustment_effect,
    calculate_earned,
    calculate_pending,
    money,
)

router = APIRouter(prefix="/api/v1")
ACTOR = "demo-owner"


def redis_from_request(request: Request) -> Redis:
    return request.app.state.redis


def _not_found(entity: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"{entity} was not found in this business.")


def _owner_response(owner: Any, business: Business, token: str) -> dict[str, Any]:
    return {
        "access_token": token,
        "token_type": "bearer",
        "owner": {"id": owner.id, "name": owner.name, "email": owner.email},
        "company": {
            "id": business.id,
            "name": business.name,
            "phone": business.phone,
            "address": business.address,
        },
    }


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
async def register_owner(
    payload: OwnerRegister,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if await db.scalar(select(Owner.id).where(Owner.email == payload.email)):
        raise HTTPException(status_code=409, detail="An owner account already uses this email.")
    business = Business(
        id=uuid4(),
        name=payload.company_name,
        phone=payload.company_phone,
        address=payload.company_address,
    )
    owner = Owner(
        business_id=business.id,
        name=payload.owner_name,
        email=payload.email,
        password_hash=hash_password(payload.password),
    )
    db.add_all([business, owner])
    try:
        await db.commit()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="An owner account already uses this email."
        ) from error
    return _owner_response(owner, business, issue_owner_token(owner.id))


@router.post("/auth/login")
async def login_owner(
    payload: OwnerLogin,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    owner = await db.scalar(select(Owner).where(Owner.email == payload.email))
    if owner is None or not verify_password(payload.password, owner.password_hash):
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    business = await db.get(Business, owner.business_id)
    if business is None:
        raise HTTPException(status_code=401, detail="Owner business is unavailable.")
    return _owner_response(owner, business, issue_owner_token(owner.id))


@router.get("/owner/profile")
async def get_owner_profile(
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    owner = await db.scalar(select(Owner).where(Owner.business_id == business_id))
    business = await db.get(Business, business_id)
    if business is None:
        raise _not_found("Business")
    return {
        "owner": (
            {"id": owner.id, "name": owner.name, "email": owner.email}
            if owner
            else {"id": None, "name": "Demo owner", "email": None}
        ),
        "company": {
            "id": business.id,
            "name": business.name,
            "phone": business.phone,
            "address": business.address,
        },
    }


async def _worker(db: AsyncSession, business_id: UUID, worker_id: UUID) -> Worker:
    result = await db.scalar(
        select(Worker).where(Worker.id == worker_id, Worker.business_id == business_id)
    )
    if result is None:
        raise _not_found("Worker")
    return result


async def _place(db: AsyncSession, business_id: UUID, place_id: UUID) -> WorkPlace:
    result = await db.scalar(
        select(WorkPlace).where(
            WorkPlace.id == place_id,
            WorkPlace.business_id == business_id,
            WorkPlace.is_active.is_(True),
        )
    )
    if result is None:
        raise _not_found("Active work place")
    return result


async def _work_type(db: AsyncSession, business_id: UUID, work_type_id: UUID) -> WorkType:
    result = await db.scalar(
        select(WorkType).where(
            WorkType.id == work_type_id,
            WorkType.business_id == business_id,
            WorkType.is_active.is_(True),
        )
    )
    if result is None:
        raise _not_found("Active work type")
    return result


def _audit(
    db: AsyncSession,
    business_id: UUID,
    action: str,
    entity_type: str,
    entity_id: UUID,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            business_id=business_id,
            actor=ACTOR,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=jsonable_encoder(details) if details else None,
        )
    )


async def _balance(db: AsyncSession, business_id: UUID, worker_id: UUID) -> dict[str, Decimal]:
    earned, deductions = (
        await db.execute(
            select(
                func.coalesce(func.sum(WorkEntry.earned), 0),
                func.coalesce(func.sum(WorkEntry.deductions), 0),
            ).where(
                WorkEntry.business_id == business_id,
                WorkEntry.worker_id == worker_id,
            )
        )
    ).one()
    advances = await db.scalar(
        select(func.coalesce(func.sum(Advance.amount), 0)).where(
            Advance.business_id == business_id,
            Advance.worker_id == worker_id,
            Advance.deleted_at.is_(None),
        )
    )
    paid = await db.scalar(
        select(func.coalesce(func.sum(SalaryPayment.amount), 0)).where(
            SalaryPayment.business_id == business_id,
            SalaryPayment.worker_id == worker_id,
        )
    )
    adjustments = (
        await db.scalars(
            select(SalaryAdjustment).where(
                SalaryAdjustment.business_id == business_id,
                SalaryAdjustment.worker_id == worker_id,
            )
        )
    ).all()
    adjustment_total = sum(
        (adjustment_effect(item.kind, item.amount) for item in adjustments),
        start=Decimal("0"),
    )
    totals = {
        "earned": money(earned),
        "advances": money(advances or 0),
        "paid": money(paid or 0),
        "deductions": money(deductions),
        "adjustments": money(adjustment_total),
    }
    totals["pending"] = calculate_pending(
        totals["earned"],
        totals["advances"],
        totals["deductions"],
        totals["paid"],
        totals["adjustments"],
    )
    return totals


@router.get("/workers")
async def list_workers(
    request: Request,
    status_filter: str | None = Query(default=None, alias="status", pattern="^(active|inactive)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {"status": status_filter, "offset": offset, "limit": limit}
    key = cache_key(business_id, "workers", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)

    statement = (
        select(Worker, WorkType.name)
        .outerjoin(
            WorkType,
            (WorkType.id == Worker.work_type_id) & (WorkType.business_id == business_id),
        )
        .where(Worker.business_id == business_id)
    )
    if status_filter:
        statement = statement.where(Worker.status == status_filter)
    rows = (await db.execute(statement.order_by(Worker.name).offset(offset).limit(limit))).all()
    payload = [
        {
            "id": worker.id,
            "name": worker.name,
            "mobile": worker.mobile,
            "joined_on": worker.joined_on,
            "work_type_id": worker.work_type_id,
            "work_type": work_type_name,
            "salary_type": worker.salary_type,
            "rate": worker.default_rate,
            "status": worker.status,
        }
        for worker, work_type_name in rows
    ]
    await set_cached(redis, key, payload)
    return payload


@router.post("/workers", status_code=status.HTTP_201_CREATED)
async def create_worker(
    payload: WorkerCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    if payload.work_type_id:
        await _work_type(db, business_id, payload.work_type_id)
    worker = Worker(
        business_id=business_id,
        name=payload.name.strip(),
        mobile=payload.mobile,
        joined_on=payload.joined_on,
        work_type_id=payload.work_type_id,
        salary_type=payload.salary_type,
        default_rate=money(payload.default_rate),
        status="active",
    )
    db.add(worker)
    await db.flush()
    _audit(db, business_id, "created", "worker", worker.id)
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {
        "id": worker.id,
        "name": worker.name,
        "mobile": worker.mobile,
        "joined_on": worker.joined_on,
        "work_type_id": worker.work_type_id,
        "salary_type": worker.salary_type,
        "rate": worker.default_rate,
        "status": worker.status,
    }


@router.patch("/workers/{worker_id}/status")
async def update_worker_status(
    worker_id: UUID,
    payload: WorkerStatusUpdate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    worker = await _worker(db, business_id, worker_id)
    prior_status = worker.status
    worker.status = payload.status
    _audit(
        db,
        business_id,
        "status_changed",
        "worker",
        worker.id,
        {"from": prior_status, "to": worker.status},
    )
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {"id": worker.id, "status": worker.status}


@router.get("/workers/{worker_id}")
async def get_worker(
    worker_id: UUID,
    request: Request,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    key = cache_key(business_id, "worker-profile", {"worker_id": worker_id})
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    worker = await _worker(db, business_id, worker_id)
    totals = await _balance(db, business_id, worker_id)
    payload = {
        "id": worker.id,
        "name": worker.name,
        "mobile": worker.mobile,
        "joined_on": worker.joined_on,
        "work_type_id": worker.work_type_id,
        "salary_type": worker.salary_type,
        "rate": worker.default_rate,
        "status": worker.status,
        **totals,
    }
    await set_cached(redis, key, payload)
    return payload


@router.post("/salary-rates", status_code=status.HTTP_201_CREATED)
async def create_salary_rate(
    payload: SalaryRateCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    work_type = await _work_type(db, business_id, payload.work_type_id)
    rate = SalaryRate(
        business_id=business_id,
        work_type_id=work_type.id,
        salary_type=payload.salary_type,
        rate=money(payload.rate),
        effective_from=payload.effective_from,
    )
    db.add(rate)
    try:
        await db.flush()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="A rate for this work type and effective date already exists.",
        ) from error
    _audit(db, business_id, "created", "salary_rate", rate.id)
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {
        "id": rate.id,
        "work_type_id": rate.work_type_id,
        "salary_type": rate.salary_type,
        "rate": rate.rate,
        "effective_from": rate.effective_from,
    }


@router.get("/salary-rates")
async def list_salary_rates(
    request: Request,
    work_type_id: UUID | None = None,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {"work_type_id": work_type_id}
    key = cache_key(business_id, "salary-rates", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    statement = (
        select(SalaryRate, WorkType.name)
        .join(
            WorkType,
            (WorkType.id == SalaryRate.work_type_id) & (WorkType.business_id == business_id),
        )
        .where(SalaryRate.business_id == business_id)
    )
    if work_type_id:
        statement = statement.where(SalaryRate.work_type_id == work_type_id)
    rows = (
        await db.execute(statement.order_by(SalaryRate.effective_from.desc(), WorkType.name))
    ).all()
    payload = [
        {
            "id": rate.id,
            "work_type_id": rate.work_type_id,
            "work_type": work_type_name,
            "salary_type": rate.salary_type,
            "rate": rate.rate,
            "effective_from": rate.effective_from,
        }
        for rate, work_type_name in rows
    ]
    await set_cached(redis, key, payload)
    return payload


@router.get("/work")
async def list_work(
    request: Request,
    from_date: date | None = None,
    to_date: date | None = None,
    worker_id: UUID | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {
        "from_date": from_date,
        "to_date": to_date,
        "worker_id": worker_id,
        "offset": offset,
        "limit": limit,
    }
    key = cache_key(business_id, "work", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    statement = (
        select(WorkEntry, DailyWork.work_date, WorkPlace.name, Worker.name, WorkType.name)
        .join(DailyWork, DailyWork.id == WorkEntry.daily_work_id)
        .join(
            WorkPlace,
            (WorkPlace.id == DailyWork.place_id) & (WorkPlace.business_id == business_id),
        )
        .join(Worker, (Worker.id == WorkEntry.worker_id) & (Worker.business_id == business_id))
        .outerjoin(
            WorkType,
            (WorkType.id == WorkEntry.work_type_id) & (WorkType.business_id == business_id),
        )
        .where(WorkEntry.business_id == business_id, DailyWork.business_id == business_id)
    )
    if from_date:
        statement = statement.where(DailyWork.work_date >= from_date)
    if to_date:
        statement = statement.where(DailyWork.work_date <= to_date)
    if worker_id:
        statement = statement.where(WorkEntry.worker_id == worker_id)
    rows = (
        await db.execute(
            statement.order_by(DailyWork.work_date.desc(), WorkEntry.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    payload = [
        {
            "id": entry.id,
            "worker_id": entry.worker_id,
            "worker_name": worker_name,
            "work_date": work_date,
            "place": place_name,
            "work_type": work_type_name,
            "method": entry.method,
            "units": entry.units,
            "rate": entry.rate,
            "earned": entry.earned,
            "deductions": entry.deductions,
            "note": entry.note,
        }
        for entry, work_date, place_name, worker_name, work_type_name in rows
    ]
    await set_cached(redis, key, payload)
    return payload


@router.post("/work", status_code=status.HTTP_201_CREATED)
async def create_work(
    payload: WorkCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    place = await _place(db, business_id, payload.place_id)
    if payload.work_date > date.today() and not payload.confirm_future_date:
        raise HTTPException(
            status_code=409,
            detail={"code": "future_date_confirmation_required"},
        )
    worker_ids = [entry.worker_id for entry in payload.entries]
    if len(set(worker_ids)) != len(worker_ids):
        raise HTTPException(
            status_code=422, detail="A worker can appear only once per work record."
        )

    workers: dict[UUID, Worker] = {}
    for entry in payload.entries:
        worker = await _worker(db, business_id, entry.worker_id)
        if worker.status != "active":
            raise HTTPException(status_code=422, detail=f"Worker {worker.name} is inactive.")
        if entry.work_type_id:
            await _work_type(db, business_id, entry.work_type_id)
        if entry.method != "custom" and entry.custom_earned is not None:
            raise HTTPException(
                status_code=422,
                detail="custom_earned can only be supplied for custom work.",
            )
        workers[worker.id] = worker

    existing_rows = (
        await db.execute(
            select(WorkEntry.worker_id, DailyWork.place_id)
            .join(DailyWork, DailyWork.id == WorkEntry.daily_work_id)
            .where(
                WorkEntry.business_id == business_id,
                DailyWork.work_date == payload.work_date,
                WorkEntry.worker_id.in_(worker_ids),
            )
        )
    ).all()
    same_place_duplicates = [
        worker_id for worker_id, place_id in existing_rows if place_id == place.id
    ]
    if same_place_duplicates:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "worker_already_recorded_at_place",
                "worker_ids": [str(item) for item in same_place_duplicates],
            },
        )
    cross_place_duplicates = [
        worker_id for worker_id, place_id in existing_rows if place_id != place.id
    ]
    if cross_place_duplicates and not payload.confirm_cross_place_duplicate:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "cross_place_duplicate_confirmation_required",
                "worker_ids": [str(item) for item in cross_place_duplicates],
            },
        )

    daily_work = await db.scalar(
        select(DailyWork).where(
            DailyWork.business_id == business_id,
            DailyWork.work_date == payload.work_date,
            DailyWork.place_id == place.id,
        )
    )
    if daily_work is None:
        daily_work = DailyWork(
            business_id=business_id,
            work_date=payload.work_date,
            place_id=place.id,
        )
        db.add(daily_work)
        try:
            await db.flush()
        except IntegrityError as error:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Work for this place and date was added concurrently; reload and retry.",
            ) from error

    created: list[WorkEntry] = []
    try:
        for draft in payload.entries:
            worker = workers[draft.worker_id]
            rate = draft.rate
            work_type_id = draft.work_type_id or worker.work_type_id
            rate_type = "daily" if draft.method == "half_day" else draft.method
            if rate is None and rate_type in {"daily", "hourly", "quantity"} and work_type_id:
                effective_rate = await db.scalar(
                    select(SalaryRate)
                    .where(
                        SalaryRate.business_id == business_id,
                        SalaryRate.work_type_id == work_type_id,
                        SalaryRate.salary_type == rate_type,
                        SalaryRate.effective_from <= payload.work_date,
                    )
                    .order_by(SalaryRate.effective_from.desc())
                    .limit(1)
                )
                if effective_rate is not None:
                    rate = effective_rate.rate
            rate = money(rate if rate is not None else worker.default_rate)
            earned = calculate_earned(
                draft.method,
                draft.units,
                rate,
                draft.custom_earned,
            )
            if draft.deductions > earned:
                if not payload.confirm_excess_deductions:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "excess_deductions_confirmation_required",
                            "worker_id": str(worker.id),
                            "earned": str(earned),
                            "deductions": str(draft.deductions),
                        },
                    )
            entry = WorkEntry(
                business_id=business_id,
                daily_work_id=daily_work.id,
                worker_id=worker.id,
                work_type_id=draft.work_type_id or worker.work_type_id,
                method=draft.method,
                units=draft.units,
                rate=rate,
                earned=earned,
                deductions=money(draft.deductions),
                note=draft.note,
            )
            db.add(entry)
            created.append(entry)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    try:
        await db.flush()
        _audit(
            db,
            business_id,
            "created",
            "daily_work",
            daily_work.id,
            {"entry_ids": [str(item.id) for item in created]},
        )
        await db.commit()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="A worker's work entry was added concurrently; reload and retry.",
        ) from error
    await invalidate_business_cache(redis, business_id)
    return {
        "daily_work_id": daily_work.id,
        "work_date": daily_work.work_date,
        "place_id": daily_work.place_id,
        "entries": [
            {
                "id": item.id,
                "worker_id": item.worker_id,
                "method": item.method,
                "units": item.units,
                "rate": item.rate,
                "earned": item.earned,
                "deductions": item.deductions,
            }
            for item in created
        ],
    }


@router.get("/advances")
async def list_advances(
    request: Request,
    worker_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {"worker_id": worker_id, "from_date": from_date, "to_date": to_date}
    key = cache_key(business_id, "advances", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    statement = (
        select(Advance, WorkPlace.name)
        .outerjoin(
            WorkPlace,
            (WorkPlace.id == Advance.place_id) & (WorkPlace.business_id == business_id),
        )
        .where(Advance.business_id == business_id, Advance.deleted_at.is_(None))
    )
    if worker_id:
        statement = statement.where(Advance.worker_id == worker_id)
    if from_date:
        statement = statement.where(Advance.advance_date >= from_date)
    if to_date:
        statement = statement.where(Advance.advance_date <= to_date)
    items = (await db.execute(statement.order_by(Advance.advance_date.desc()))).all()
    payload = [
        {
            "id": item.id,
            "worker_id": item.worker_id,
            "place_id": item.place_id,
            "place": place_name,
            "amount": item.amount,
            "advance_date": item.advance_date,
            "note": item.note,
        }
        for item, place_name in items
    ]
    await set_cached(redis, key, payload)
    return payload


@router.post("/advances", status_code=status.HTTP_201_CREATED)
async def create_advance(
    payload: AdvanceCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    await _worker(db, business_id, payload.worker_id)
    if payload.place_id:
        await _place(db, business_id, payload.place_id)
    item = Advance(
        business_id=business_id,
        worker_id=payload.worker_id,
        place_id=payload.place_id,
        amount=money(payload.amount),
        advance_date=payload.advance_date,
        note=payload.note,
    )
    db.add(item)
    await db.flush()
    _audit(db, business_id, "created", "advance", item.id)
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {
        "id": item.id,
        "worker_id": item.worker_id,
        "place_id": item.place_id,
        "amount": item.amount,
        "advance_date": item.advance_date,
        "note": item.note,
    }


@router.delete("/advances/{advance_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_advance(
    advance_id: UUID,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> None:
    item = await db.scalar(
        select(Advance).where(
            Advance.id == advance_id,
            Advance.business_id == business_id,
            Advance.deleted_at.is_(None),
        )
    )
    if item is None:
        raise _not_found("Advance")
    item.deleted_at = datetime.now(UTC)
    _audit(db, business_id, "soft_deleted", "advance", item.id)
    await db.commit()
    await invalidate_business_cache(redis, business_id)


@router.get("/payments")
async def list_payments(
    request: Request,
    worker_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {"worker_id": worker_id, "from_date": from_date, "to_date": to_date}
    key = cache_key(business_id, "payments", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    statement = (
        select(SalaryPayment, WorkPlace.name)
        .outerjoin(
            WorkPlace,
            (WorkPlace.id == SalaryPayment.place_id) & (WorkPlace.business_id == business_id),
        )
        .where(SalaryPayment.business_id == business_id)
    )
    if worker_id:
        statement = statement.where(SalaryPayment.worker_id == worker_id)
    if from_date:
        statement = statement.where(SalaryPayment.payment_date >= from_date)
    if to_date:
        statement = statement.where(SalaryPayment.payment_date <= to_date)
    items = (await db.execute(statement.order_by(SalaryPayment.payment_date.desc()))).all()
    payload = [
        {
            "id": item.id,
            "worker_id": item.worker_id,
            "place_id": item.place_id,
            "place": place_name,
            "amount": item.amount,
            "payment_date": item.payment_date,
            "mode": item.mode,
            "note": item.note,
            "reversal_of_id": item.reversal_of_id,
        }
        for item, place_name in items
    ]
    await set_cached(redis, key, payload)
    return payload


@router.post("/payments", status_code=status.HTTP_201_CREATED)
async def create_payment(
    payload: PaymentCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    await _worker(db, business_id, payload.worker_id)
    if payload.place_id:
        await _place(db, business_id, payload.place_id)
    totals = await _balance(db, business_id, payload.worker_id)
    if money(payload.amount) > max(totals["pending"], Decimal("0")):
        if not payload.overpayment_confirmed:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "overpayment_confirmation_required",
                    "pending": str(totals["pending"]),
                },
            )
    payment = SalaryPayment(
        business_id=business_id,
        worker_id=payload.worker_id,
        place_id=payload.place_id,
        amount=money(payload.amount),
        payment_date=payload.payment_date,
        mode=payload.mode,
        note=payload.note,
    )
    db.add(payment)
    await db.flush()
    _audit(
        db,
        business_id,
        "created",
        "salary_payment",
        payment.id,
        {"amount": str(payment.amount), "worker_id": str(payment.worker_id)},
    )
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {
        "id": payment.id,
        "worker_id": payment.worker_id,
        "place_id": payment.place_id,
        "place": (
            await db.scalar(select(WorkPlace.name).where(WorkPlace.id == payment.place_id))
            if payment.place_id
            else None
        ),
        "amount": payment.amount,
        "payment_date": payment.payment_date,
        "mode": payment.mode,
        "note": payment.note,
        "pending_after_payment": calculate_pending(
            totals["earned"],
            totals["advances"],
            totals["deductions"],
            totals["paid"] + payment.amount,
            totals["adjustments"],
        ),
    }


@router.post("/payments/{payment_id}/reverse", status_code=status.HTTP_201_CREATED)
async def reverse_payment(
    payment_id: UUID,
    reason: str = Query(min_length=1, max_length=2000),
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    original = await db.scalar(
        select(SalaryPayment).where(
            SalaryPayment.id == payment_id,
            SalaryPayment.business_id == business_id,
            SalaryPayment.reversal_of_id.is_(None),
        )
    )
    if original is None:
        raise _not_found("Payment")
    existing_reversal = await db.scalar(
        select(SalaryPayment.id).where(
            SalaryPayment.business_id == business_id,
            SalaryPayment.reversal_of_id == original.id,
        )
    )
    if existing_reversal is not None:
        raise HTTPException(status_code=409, detail="This payment has already been reversed.")
    reversal = SalaryPayment(
        business_id=business_id,
        worker_id=original.worker_id,
        amount=-original.amount,
        payment_date=date.today(),
        mode=original.mode,
        place_id=original.place_id,
        note=f"Reversal: {reason.strip()}",
        reversal_of_id=original.id,
    )
    db.add(reversal)
    try:
        await db.flush()
        _audit(
            db,
            business_id,
            "reversed",
            "salary_payment",
            original.id,
            {"reversal_id": str(reversal.id), "reason": reason.strip()},
        )
        await db.commit()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="This payment has already been reversed."
        ) from error
    await invalidate_business_cache(redis, business_id)
    return {
        "id": reversal.id,
        "reversal_of_id": original.id,
        "worker_id": reversal.worker_id,
        "amount": reversal.amount,
        "payment_date": reversal.payment_date,
    }


@router.get("/adjustments")
async def list_adjustments(
    request: Request,
    worker_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {"worker_id": worker_id, "from_date": from_date, "to_date": to_date}
    key = cache_key(business_id, "adjustments", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    statement = select(SalaryAdjustment).where(SalaryAdjustment.business_id == business_id)
    if worker_id:
        statement = statement.where(SalaryAdjustment.worker_id == worker_id)
    if from_date:
        statement = statement.where(SalaryAdjustment.adjustment_date >= from_date)
    if to_date:
        statement = statement.where(SalaryAdjustment.adjustment_date <= to_date)
    items = (await db.scalars(statement.order_by(SalaryAdjustment.adjustment_date.desc()))).all()
    payload = [
        {
            "id": item.id,
            "worker_id": item.worker_id,
            "amount": item.amount,
            "kind": item.kind,
            "adjustment_date": item.adjustment_date,
            "note": item.note,
        }
        for item in items
    ]
    await set_cached(redis, key, payload)
    return payload


@router.post("/adjustments", status_code=status.HTTP_201_CREATED)
async def create_adjustment(
    payload: AdjustmentCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    await _worker(db, business_id, payload.worker_id)
    if payload.kind != "correction" and payload.amount < 0:
        raise HTTPException(
            status_code=422, detail="Bonus and deduction amounts cannot be negative."
        )
    item = SalaryAdjustment(
        business_id=business_id,
        worker_id=payload.worker_id,
        amount=money(payload.amount),
        kind=payload.kind,
        adjustment_date=payload.adjustment_date,
        note=payload.note,
    )
    db.add(item)
    await db.flush()
    _audit(db, business_id, "created", "salary_adjustment", item.id)
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {
        "id": item.id,
        "worker_id": item.worker_id,
        "amount": item.amount,
        "kind": item.kind,
        "adjustment_date": item.adjustment_date,
        "note": item.note,
    }


@router.get("/expenses")
async def list_expenses(
    request: Request,
    from_date: date | None = None,
    to_date: date | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    filters = {"from_date": from_date, "to_date": to_date, "offset": offset, "limit": limit}
    key = cache_key(business_id, "expenses", filters)
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    statement = select(Expense).where(Expense.business_id == business_id)
    if from_date:
        statement = statement.where(Expense.expense_date >= from_date)
    if to_date:
        statement = statement.where(Expense.expense_date <= to_date)
    items = (
        await db.scalars(
            statement.order_by(Expense.expense_date.desc()).offset(offset).limit(limit)
        )
    ).all()
    payload = [
        {
            "id": item.id,
            "amount": item.amount,
            "category": item.category,
            "expense_date": item.expense_date,
            "note": item.note,
        }
        for item in items
    ]
    await set_cached(redis, key, payload)
    return payload


@router.post("/expenses", status_code=status.HTTP_201_CREATED)
async def create_expense(
    payload: ExpenseCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    item = Expense(
        business_id=business_id,
        amount=money(payload.amount),
        category=payload.category.strip(),
        expense_date=payload.expense_date,
        note=payload.note,
    )
    db.add(item)
    await db.flush()
    _audit(db, business_id, "created", "expense", item.id)
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {
        "id": item.id,
        "amount": item.amount,
        "category": item.category,
        "expense_date": item.expense_date,
        "note": item.note,
    }


@router.get("/master-data")
async def list_master_data(
    request: Request,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    key = cache_key(business_id, "master-data", {})
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    places = (
        await db.scalars(
            select(WorkPlace).where(WorkPlace.business_id == business_id).order_by(WorkPlace.name)
        )
    ).all()
    work_types = (
        await db.scalars(
            select(WorkType).where(WorkType.business_id == business_id).order_by(WorkType.name)
        )
    ).all()
    payload = {
        "places": [
            {"id": item.id, "name": item.name, "is_active": item.is_active} for item in places
        ],
        "work_types": [
            {"id": item.id, "name": item.name, "is_active": item.is_active} for item in work_types
        ],
    }
    await set_cached(redis, key, payload)
    return payload


async def _create_master_item(
    db: AsyncSession,
    business_id: UUID,
    item_type: str,
    name: str,
) -> dict[str, Any]:
    model = WorkPlace if item_type == "work-place" else WorkType
    item = model(business_id=business_id, name=name.strip(), is_active=True)
    db.add(item)
    try:
        await db.flush()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail=f"That {item_type} name already exists."
        ) from error
    _audit(db, business_id, "created", item_type, item.id)
    await db.commit()
    return {"id": item.id, "name": item.name, "is_active": item.is_active}


@router.post("/master-data/places", status_code=status.HTTP_201_CREATED)
async def create_place(
    payload: MasterDataCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    result = await _create_master_item(db, business_id, "work-place", payload.name)
    await invalidate_business_cache(redis, business_id)
    return result


@router.post("/master-data/work-types", status_code=status.HTTP_201_CREATED)
async def create_work_type(
    payload: MasterDataCreate,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    result = await _create_master_item(db, business_id, "work-type", payload.name)
    await invalidate_business_cache(redis, business_id)
    return result


@router.patch("/master-data/places/{place_id}/status")
async def update_place_status(
    place_id: UUID,
    is_active: bool,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    item = await db.scalar(
        select(WorkPlace).where(WorkPlace.id == place_id, WorkPlace.business_id == business_id)
    )
    if item is None:
        raise _not_found("Work place")
    item.is_active = is_active
    _audit(db, business_id, "status_changed", "work_place", item.id, {"is_active": is_active})
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {"id": item.id, "is_active": item.is_active}


@router.patch("/master-data/work-types/{work_type_id}/status")
async def update_work_type_status(
    work_type_id: UUID,
    is_active: bool,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    item = await db.scalar(
        select(WorkType).where(
            WorkType.id == work_type_id,
            WorkType.business_id == business_id,
        )
    )
    if item is None:
        raise _not_found("Work type")
    item.is_active = is_active
    _audit(db, business_id, "status_changed", "work_type", item.id, {"is_active": is_active})
    await db.commit()
    await invalidate_business_cache(redis, business_id)
    return {"id": item.id, "is_active": item.is_active}


@router.get("/dashboard")
async def get_dashboard(
    request: Request,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    key = cache_key(business_id, "dashboard", {})
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    active_workers = await db.scalar(
        select(func.count(Worker.id)).where(
            Worker.business_id == business_id,
            Worker.status == "active",
        )
    )
    today_count = await db.scalar(
        select(func.count(WorkEntry.id))
        .join(DailyWork, DailyWork.id == WorkEntry.daily_work_id)
        .where(
            WorkEntry.business_id == business_id,
            DailyWork.work_date == date.today(),
        )
    )
    earned, deductions = (
        await db.execute(
            select(
                func.coalesce(func.sum(WorkEntry.earned), 0),
                func.coalesce(func.sum(WorkEntry.deductions), 0),
            ).where(WorkEntry.business_id == business_id)
        )
    ).one()
    advances = await db.scalar(
        select(func.coalesce(func.sum(Advance.amount), 0)).where(
            Advance.business_id == business_id,
            Advance.deleted_at.is_(None),
        )
    )
    paid = await db.scalar(
        select(func.coalesce(func.sum(SalaryPayment.amount), 0)).where(
            SalaryPayment.business_id == business_id
        )
    )
    adjustment_rows = (
        await db.scalars(
            select(SalaryAdjustment).where(SalaryAdjustment.business_id == business_id)
        )
    ).all()
    adjustment_total = sum(
        (adjustment_effect(item.kind, item.amount) for item in adjustment_rows),
        start=Decimal("0"),
    )
    expense_total = await db.scalar(
        select(func.coalesce(func.sum(Expense.amount), 0)).where(Expense.business_id == business_id)
    )
    payload = {
        "date": date.today(),
        "active_workers": active_workers or 0,
        "work_entries_today": today_count or 0,
        "earned": money(earned),
        "advances": money(advances or 0),
        "paid": money(paid or 0),
        "deductions": money(deductions),
        "adjustments": money(adjustment_total),
        "pending": calculate_pending(
            money(earned),
            money(advances or 0),
            money(deductions),
            money(paid or 0),
            money(adjustment_total),
        ),
        "expenses": money(expense_total or 0),
    }
    await set_cached(redis, key, payload)
    return payload


async def _statement_data(
    db: AsyncSession, business_id: UUID, payload: StatementFilter
) -> dict[str, Any]:
    if payload.from_date and payload.to_date and payload.from_date > payload.to_date:
        raise HTTPException(status_code=422, detail="from_date cannot be after to_date.")
    entry_query = (
        select(WorkEntry, DailyWork.work_date, WorkPlace.name, Worker.name, WorkType.name)
        .join(DailyWork, DailyWork.id == WorkEntry.daily_work_id)
        .join(
            WorkPlace,
            (WorkPlace.id == DailyWork.place_id) & (WorkPlace.business_id == business_id),
        )
        .join(Worker, (Worker.id == WorkEntry.worker_id) & (Worker.business_id == business_id))
        .outerjoin(
            WorkType,
            (WorkType.id == WorkEntry.work_type_id) & (WorkType.business_id == business_id),
        )
        .where(WorkEntry.business_id == business_id, DailyWork.business_id == business_id)
    )
    if payload.from_date:
        entry_query = entry_query.where(DailyWork.work_date >= payload.from_date)
    if payload.to_date:
        entry_query = entry_query.where(DailyWork.work_date <= payload.to_date)
    if payload.worker_ids:
        entry_query = entry_query.where(WorkEntry.worker_id.in_(payload.worker_ids))
    if payload.work_type_id:
        entry_query = entry_query.where(WorkEntry.work_type_id == payload.work_type_id)
    if payload.place_id:
        entry_query = entry_query.where(DailyWork.place_id == payload.place_id)
    entry_rows = (await db.execute(entry_query.order_by(DailyWork.work_date))).all()

    workers_query = select(Worker).where(Worker.business_id == business_id)
    if payload.worker_ids:
        workers_query = workers_query.where(Worker.id.in_(payload.worker_ids))
    worker_records = (await db.scalars(workers_query.order_by(Worker.name))).all()
    worker_ids = {worker.id for worker in worker_records}
    for entry, *_ in entry_rows:
        worker_ids.add(entry.worker_id)
    if payload.worker_ids:
        worker_ids.intersection_update(payload.worker_ids)
    worker_records = [worker for worker in worker_records if worker.id in worker_ids]
    accumulators: dict[UUID, dict[str, Any]] = {
        worker.id: {
            "worker_id": worker.id,
            "worker_name": worker.name,
            "earned": Decimal("0"),
            "advances": Decimal("0"),
            "other_deductions": Decimal("0"),
            "paid": Decimal("0"),
            "adjustments": Decimal("0"),
            "work": [],
        }
        for worker in worker_records
    }
    for entry, work_date, place_name, worker_name, work_type_name in entry_rows:
        data = accumulators.setdefault(
            entry.worker_id,
            {
                "worker_id": entry.worker_id,
                "worker_name": worker_name,
                "earned": Decimal("0"),
                "advances": Decimal("0"),
                "other_deductions": Decimal("0"),
                "paid": Decimal("0"),
                "adjustments": Decimal("0"),
                "work": [],
            },
        )
        data["earned"] += entry.earned
        data["other_deductions"] += entry.deductions
        if payload.format == "detailed":
            data["work"].append(
                {
                    "work_date": work_date,
                    "place": place_name,
                    "work_type": work_type_name,
                    "method": entry.method,
                    "units": entry.units,
                    "rate": entry.rate,
                    "earned": entry.earned,
                    "deductions": entry.deductions,
                }
            )

    for model, date_field, key in (
        (Advance, Advance.advance_date, "advances"),
        (SalaryPayment, SalaryPayment.payment_date, "paid"),
        (SalaryAdjustment, SalaryAdjustment.adjustment_date, "adjustments"),
    ):
        query = select(model).where(
            model.business_id == business_id,
            model.worker_id.in_(worker_ids) if worker_ids else False,
        )
        if model is Advance:
            query = query.where(Advance.deleted_at.is_(None))
        if payload.from_date:
            query = query.where(date_field >= payload.from_date)
        if payload.to_date:
            query = query.where(date_field <= payload.to_date)
        for item in (await db.scalars(query)).all():
            if key == "adjustments":
                accumulators[item.worker_id][key] += adjustment_effect(item.kind, item.amount)
            else:
                accumulators[item.worker_id][key] += item.amount

    worker_summaries = []
    for item in accumulators.values():
        for key in ("earned", "advances", "other_deductions", "paid", "adjustments"):
            item[key] = money(item[key])
        item["pending"] = calculate_pending(
            item["earned"],
            item["advances"],
            item["other_deductions"],
            item["paid"],
            item["adjustments"],
        )
        worker_summaries.append(item)
    totals = {
        key: money(sum((item[key] for item in worker_summaries), start=Decimal("0")))
        for key in ("earned", "advances", "other_deductions", "paid", "adjustments", "pending")
    }
    return {
        "from_date": payload.from_date,
        "to_date": payload.to_date,
        "format": payload.format,
        "workers": worker_summaries,
        "totals": totals,
    }


@router.post("/statements/preview")
async def preview_statement(
    payload: StatementFilter,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _statement_data(db, business_id, payload)


def _render_statement_pdf(statement: dict[str, Any], business_name: str) -> bytes:
    text_values = [business_name]
    for worker in statement["workers"]:
        text_values.append(worker["worker_name"])
        text_values.extend(
            str(value)
            for work in worker["work"]
            for value in (work["place"], work["work_type"] or "")
        )
    font_path = get_settings().pdf_font_path
    has_non_latin = any(not value.isascii() for value in text_values)
    if has_non_latin and font_path is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "A Unicode TTF font must be configured with PDF_FONT_PATH for names or labels "
                "outside the built-in PDF font's character set. You can also upload a PDF "
                "generated by the mobile app."
            ),
        )
    font_name = "Helvetica"
    if font_path is not None:
        pdfmetrics.registerFont(TTFont("StatementFont", str(font_path)))
        font_name = "StatementFont"
    currency = "₹" if font_path is not None else "INR "
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 48
    pdf.setTitle("Easy Company salary statement")
    pdf.setFont(font_name, 16)
    pdf.drawString(40, y, business_name)
    y -= 26
    pdf.setFont(font_name, 12)
    pdf.drawString(40, y, "Salary statement")
    y -= 20
    pdf.setFont(font_name, 9)
    pdf.drawString(
        40,
        y,
        f"Period: {statement['from_date'] or 'All'} to {statement['to_date'] or 'All'}",
    )
    y -= 24
    for worker in statement["workers"]:
        if y < 72:
            pdf.showPage()
            y = height - 48
            pdf.setFont(font_name, 9)
        pdf.setFont(font_name, 10)
        pdf.drawString(40, y, str(worker["worker_name"])[:70])
        y -= 15
        pdf.setFont(font_name, 9)
        line = (
            f"Earned {currency}{worker['earned']} | Advances {currency}{worker['advances']} | "
            f"Deductions {currency}{worker['other_deductions']} | "
            f"Paid {currency}{worker['paid']} | "
            f"Pending {currency}{worker['pending']}"
        )
        pdf.drawString(48, y, line[:120])
        y -= 18
        if statement["format"] == "detailed":
            for work in worker["work"]:
                if y < 56:
                    pdf.showPage()
                    y = height - 48
                    pdf.setFont(font_name, 9)
                line = (
                    f"{work['work_date']} | {work['place']} | {work['work_type'] or '-'} | "
                    f"{work['method']} x {work['units']} | {currency}{work['earned']}"
                )
                pdf.drawString(56, y, line[:110])
                y -= 13
    y -= 10
    if y < 60:
        pdf.showPage()
        y = height - 48
    pdf.setFont(font_name, 10)
    pdf.drawString(
        40,
        y,
        f"Total earned {currency}{statement['totals']['earned']} | "
        f"Total paid {currency}{statement['totals']['paid']} | "
        f"Pending {currency}{statement['totals']['pending']}",
    )
    pdf.save()
    return buffer.getvalue()


async def _store_statement(
    db: AsyncSession,
    business_id: UUID,
    data: bytes,
    file_name: str,
    from_date: date | None,
    to_date: date | None,
) -> StatementDocument:
    if not data.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="The uploaded document is not a valid PDF.")
    settings = get_settings()
    if len(data) > settings.max_pdf_bytes:
        raise HTTPException(status_code=413, detail="PDF exceeds the configured 15 MB size limit.")
    document_id = uuid4()
    relative_path = Path(str(business_id)) / f"{document_id}.pdf"
    root = settings.pdf_storage_path.resolve()
    path = (root / relative_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    document = StatementDocument(
        id=document_id,
        business_id=business_id,
        from_date=from_date,
        to_date=to_date,
        file_name=Path(file_name.replace("\\", "/")).name[:255] or f"{document_id}.pdf",
        relative_path=relative_path.as_posix(),
    )
    db.add(document)
    _audit(db, business_id, "created", "statement_document", document.id)
    try:
        await db.commit()
    except SQLAlchemyError:
        path.unlink(missing_ok=True)
        raise
    return document


@router.post("/statements/generate", status_code=status.HTTP_201_CREATED)
async def generate_statement(
    payload: StatementFilter,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    statement = await _statement_data(db, business_id, payload)
    business = await db.get(Business, business_id)
    business_name = business.name if business else get_settings().demo_business_name
    file_name = f"salary-statement-{payload.from_date or 'all'}-{payload.to_date or 'all'}.pdf"
    document = await _store_statement(
        db,
        business_id,
        _render_statement_pdf(statement, business_name),
        file_name,
        payload.from_date,
        payload.to_date,
    )
    await invalidate_business_cache(redis, business_id)
    return {
        "id": document.id,
        "file_name": document.file_name,
        "download_url": f"/api/v1/statements/{document.id}/pdf",
        "created_at": document.created_at,
    }


@router.post("/statements/upload", status_code=status.HTTP_201_CREATED)
async def upload_statement(
    file: UploadFile = File(...),
    from_date: date | None = Form(default=None),
    to_date: date | None = Form(default=None),
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> dict[str, Any]:
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date cannot be after to_date.")
    data = await file.read(get_settings().max_pdf_bytes + 1)
    document = await _store_statement(
        db,
        business_id,
        data,
        file.filename or "uploaded-statement.pdf",
        from_date,
        to_date,
    )
    await invalidate_business_cache(redis, business_id)
    return {
        "id": document.id,
        "file_name": document.file_name,
        "download_url": f"/api/v1/statements/{document.id}/pdf",
        "created_at": document.created_at,
    }


@router.get("/statements")
async def list_statements(
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(redis_from_request),
) -> Any:
    key = cache_key(business_id, "statements", {"offset": offset, "limit": limit})
    cached = await get_cached(redis, key)
    if cached is not None:
        return JSONResponse(content=cached)
    items = (
        await db.scalars(
            select(StatementDocument)
            .where(StatementDocument.business_id == business_id)
            .order_by(StatementDocument.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    payload = [
        {
            "id": item.id,
            "from_date": item.from_date,
            "to_date": item.to_date,
            "file_name": item.file_name,
            "created_at": item.created_at,
            "download_url": f"/api/v1/statements/{item.id}/pdf",
        }
        for item in items
    ]
    await set_cached(redis, key, payload)
    return payload


@router.get("/statements/{document_id}/pdf")
async def download_statement(
    document_id: UUID,
    business_id: UUID = Depends(demo_business_id),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    document = await db.scalar(
        select(StatementDocument).where(
            StatementDocument.id == document_id,
            StatementDocument.business_id == business_id,
        )
    )
    if document is None:
        raise _not_found("Statement")
    root = get_settings().pdf_storage_path.resolve()
    path = (root / document.relative_path).resolve()
    if root not in path.parents:
        raise HTTPException(
            status_code=500, detail="Stored PDF path is outside the configured storage."
        )
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The PDF file is missing from storage.")
    return FileResponse(path, media_type="application/pdf", filename=document.file_name)
