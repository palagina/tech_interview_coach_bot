"""add_user_bot_deleted_at

Revision ID: e5f7a9c1b3d5
Revises: d4e6f8a0b2c4
Create Date: 2026-08-28 00:10:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e5f7a9c1b3d5'
down_revision: str | Sequence[str] | None = 'd4e6f8a0b2c4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Marks users whose DM is unreachable because they blocked/deleted the bot.
    # null = reachable; a timestamp = when we first detected the block.
    op.add_column(
        "users",
        sa.Column("bot_deleted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "bot_deleted_at")
