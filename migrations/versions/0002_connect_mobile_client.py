"""Add columns and constraints required by the mobile API integration.

Revision ID: 0002_mobile_api
Revises: 0001_initial
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0002_mobile_api"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _column_exists(table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return column_name in {column["name"] for column in inspector.get_columns(table_name)}


def _constraint_exists(table_name: str, constraint_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(
        constraint.get("name") == constraint_name
        for constraint in inspector.get_unique_constraints(table_name)
    )


def upgrade() -> None:
    if context.is_offline_mode():
        op.add_column("workers", sa.Column("joined_on", sa.Date(), nullable=True))
        for table_name, constraint_name, columns in (
            (
                "salary_rates",
                "uq_salary_rate_effective_date",
                ("business_id", "work_type_id", "salary_type", "effective_from"),
            ),
            (
                "daily_work",
                "uq_daily_work_business_date_place",
                ("business_id", "work_date", "place_id"),
            ),
            (
                "work_entries",
                "uq_work_entry_daily_worker",
                ("daily_work_id", "worker_id"),
            ),
            (
                "salary_payments",
                "uq_salary_payment_single_reversal",
                ("reversal_of_id",),
            ),
        ):
            op.create_unique_constraint(constraint_name, table_name, columns)
        return

    if not _column_exists("workers", "joined_on"):
        op.add_column("workers", sa.Column("joined_on", sa.Date(), nullable=True))

    constraints = (
        (
            "salary_rates",
            "uq_salary_rate_effective_date",
            ("business_id", "work_type_id", "salary_type", "effective_from"),
        ),
        (
            "daily_work",
            "uq_daily_work_business_date_place",
            ("business_id", "work_date", "place_id"),
        ),
        (
            "work_entries",
            "uq_work_entry_daily_worker",
            ("daily_work_id", "worker_id"),
        ),
        (
            "salary_payments",
            "uq_salary_payment_single_reversal",
            ("reversal_of_id",),
        ),
    )
    for table_name, constraint_name, columns in constraints:
        if not _constraint_exists(table_name, constraint_name):
            op.create_unique_constraint(constraint_name, table_name, columns)


def downgrade() -> None:
    constraints = (
        ("salary_payments", "uq_salary_payment_single_reversal"),
        ("work_entries", "uq_work_entry_daily_worker"),
        ("daily_work", "uq_daily_work_business_date_place"),
        ("salary_rates", "uq_salary_rate_effective_date"),
    )
    for table_name, constraint_name in constraints:
        if context.is_offline_mode() or _constraint_exists(table_name, constraint_name):
            op.drop_constraint(constraint_name, table_name, type_="unique")
    if context.is_offline_mode() or _column_exists("workers", "joined_on"):
        op.drop_column("workers", "joined_on")
