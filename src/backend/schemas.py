import re
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

SalaryType = Literal["daily", "hourly", "quantity", "custom"]
WorkMethod = Literal["daily", "half_day", "hourly", "quantity", "custom"]
PaymentMode = Literal["cash", "upi", "bank_transfer"]
AdjustmentKind = Literal["bonus", "deduction", "correction"]


class APIModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class OwnerRegister(APIModel):
    owner_name: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=128)
    company_name: str = Field(min_length=1, max_length=160)
    company_phone: str | None = Field(default=None, max_length=32)
    company_address: str | None = Field(default=None, max_length=2000)

    @field_validator("owner_name", "company_name")
    @classmethod
    def strip_required_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank.")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise ValueError("Enter a valid email address.")
        return value


class OwnerLogin(APIModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class WorkerCreate(APIModel):
    name: str = Field(min_length=1, max_length=160)
    mobile: str | None = Field(default=None, max_length=32)
    joined_on: date | None = None
    work_type_id: UUID | None = None
    salary_type: SalaryType = "daily"
    default_rate: Decimal = Field(ge=0, max_digits=12, decimal_places=2)

    @field_validator("name")
    @classmethod
    def strip_worker_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Worker name cannot be blank.")
        return value


class WorkerStatusUpdate(APIModel):
    status: Literal["active", "inactive"]


class WorkEntryDraft(APIModel):
    worker_id: UUID
    work_type_id: UUID | None = None
    method: WorkMethod
    units: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    rate: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    custom_earned: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    deductions: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2)
    note: str | None = Field(default=None, max_length=2000)


class WorkCreate(APIModel):
    work_date: date
    place_id: UUID
    confirm_cross_place_duplicate: bool = False
    confirm_future_date: bool = False
    confirm_excess_deductions: bool = False
    entries: list[WorkEntryDraft] = Field(min_length=1, max_length=200)


class AdvanceCreate(APIModel):
    worker_id: UUID
    place_id: UUID | None = None
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    advance_date: date
    note: str = Field(default="", max_length=2000)


class PaymentCreate(APIModel):
    worker_id: UUID
    place_id: UUID | None = None
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    payment_date: date
    mode: PaymentMode
    note: str = Field(default="", max_length=2000)
    overpayment_confirmed: bool = False


class AdjustmentCreate(APIModel):
    worker_id: UUID
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    kind: AdjustmentKind
    adjustment_date: date
    note: str = Field(default="", max_length=2000)


class ExpenseCreate(APIModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    category: str = Field(min_length=1, max_length=120)
    expense_date: date
    note: str = Field(default="", max_length=2000)


class MasterDataCreate(APIModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def strip_master_data_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Name cannot be blank.")
        return value


class SalaryRateCreate(APIModel):
    work_type_id: UUID
    salary_type: Literal["daily", "hourly", "quantity"]
    rate: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    effective_from: date


class StatementFilter(APIModel):
    from_date: date | None = None
    to_date: date | None = None
    worker_ids: list[UUID] = Field(default_factory=list, max_length=200)
    work_type_id: UUID | None = None
    place_id: UUID | None = None
    format: Literal["summary", "detailed"] = "detailed"


class StatementDocumentRead(APIModel):
    id: UUID
    from_date: date | None
    to_date: date | None
    file_name: str
    created_at: datetime


class WorkerBalance(APIModel):
    earned: Decimal
    advances: Decimal
    paid: Decimal
    deductions: Decimal
    adjustments: Decimal
    pending: Decimal
