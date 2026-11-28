"""Add owner accounts and optional place attribution for ledger entries.

Revision ID: 0003_owner_accounts
Revises: 0002_mobile_api
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_owner_accounts"
down_revision = "0002_mobile_api"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("businesses", sa.Column("phone", sa.String(length=32), nullable=True))
    op.add_column("businesses", sa.Column("address", sa.Text(), nullable=True))
    op.create_table(
        "owners",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("password_hash", sa.String(length=256), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("business_id", name="uq_owners_business"),
        sa.UniqueConstraint("email", name="uq_owners_email"),
    )
    op.add_column("advances", sa.Column("place_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_advances_place_id_work_places",
        "advances",
        "work_places",
        ["place_id"],
        ["id"],
    )
    op.add_column("salary_payments", sa.Column("place_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_salary_payments_place_id_work_places",
        "salary_payments",
        "work_places",
        ["place_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_salary_payments_place_id_work_places", "salary_payments", type_="foreignkey"
    )
    op.drop_column("salary_payments", "place_id")
    op.drop_constraint("fk_advances_place_id_work_places", "advances", type_="foreignkey")
    op.drop_column("advances", "place_id")
    op.drop_table("owners")
    op.drop_column("businesses", "address")
    op.drop_column("businesses", "phone")
