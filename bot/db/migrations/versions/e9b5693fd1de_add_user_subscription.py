"""add_user_subscription

Revision ID: e9b5693fd1de
Revises: 290ee8951869
Create Date: 2026-07-01 13:22:23.348892

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9b5693fd1de'
down_revision: Union[str, Sequence[str], None] = '290ee8951869'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("is_subscribed", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "users",
        sa.Column("subscribed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "subscribed_at")
    op.drop_column("users", "is_subscribed")
