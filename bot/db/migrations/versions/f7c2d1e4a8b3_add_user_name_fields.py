"""add_user_name_fields

Revision ID: f7c2d1e4a8b3
Revises: b3f1a2c4d5e6
Create Date: 2026-07-07 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f7c2d1e4a8b3'
down_revision: Union[str, Sequence[str], None] = 'b3f1a2c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("username", sa.String(128), nullable=True))
    op.add_column("users", sa.Column("first_name", sa.String(256), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "first_name")
    op.drop_column("users", "username")
