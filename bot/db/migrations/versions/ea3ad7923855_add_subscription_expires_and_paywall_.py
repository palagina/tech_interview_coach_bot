"""add_subscription_expires_and_paywall_hits

Revision ID: ea3ad7923855
Revises: e9b5693fd1de
Create Date: 2026-07-01 13:29:27.197606

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ea3ad7923855'
down_revision: Union[str, Sequence[str], None] = 'e9b5693fd1de'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("subscription_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("paywall_hit_count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("users", "paywall_hit_count")
    op.drop_column("users", "subscription_expires_at")
