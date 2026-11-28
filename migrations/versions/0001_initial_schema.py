"""Create the initial Easy Company schema.

Revision ID: 0001_initial
Revises:
"""

from alembic import op
from sqlalchemy import MetaData

from backend.models import Base

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def _initial_metadata() -> MetaData:
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name == "owners":
            continue
        table.to_metadata(metadata)

    later_columns = (
        ("businesses", "phone"),
        ("businesses", "address"),
        ("workers", "joined_on"),
        ("advances", "place_id"),
        ("salary_payments", "place_id"),
    )
    for table_name, column_name in later_columns:
        table = metadata.tables[table_name]
        for constraint in list(table.constraints):
            if column_name in constraint.columns:
                table.constraints.remove(constraint)
        table._columns.remove(table.c[column_name])

    later_constraints = {
        "uq_salary_rate_effective_date",
        "uq_daily_work_business_date_place",
        "uq_work_entry_daily_worker",
        "uq_salary_payment_single_reversal",
    }
    for table in metadata.tables.values():
        for constraint in list(table.constraints):
            if constraint.name in later_constraints:
                table.constraints.remove(constraint)
    return metadata


def upgrade() -> None:
    _initial_metadata().create_all(bind=op.get_bind())


def downgrade() -> None:
    _initial_metadata().drop_all(bind=op.get_bind())
