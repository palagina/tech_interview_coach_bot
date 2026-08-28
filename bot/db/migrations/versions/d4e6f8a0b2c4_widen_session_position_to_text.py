"""widen_session_position_to_text

Revision ID: d4e6f8a0b2c4
Revises: a1b2c3d4e5f6
Create Date: 2026-08-28 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd4e6f8a0b2c4'
down_revision: str | Sequence[str] | None = 'a1b2c3d4e5f6'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Job title + additional info are now captured in a single message, so the
    # position field can hold arbitrarily long text (previously capped at 255).
    op.alter_column(
        "sessions",
        "position",
        existing_type=sa.String(255),
        type_=sa.Text(),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "sessions",
        "position",
        existing_type=sa.Text(),
        type_=sa.String(255),
        existing_nullable=False,
    )
