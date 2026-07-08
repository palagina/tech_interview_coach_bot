import os
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from bot.db.models import Base


def _build_database_url() -> str:
    # Allow override via full DATABASE_URL, otherwise build from parts.
    url = os.environ.get("DATABASE_URL")
    if url:
        # SQLAlchemy async requires postgresql+asyncpg://
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    user = os.environ.get("POSTGRES_USER", "interview")
    password = os.environ.get("POSTGRES_PASSWORD", "interview")
    db = os.environ.get("POSTGRES_DB", "interview_bot")
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}"


engine = create_async_engine(_build_database_url(), echo=False, pool_pre_ping=True)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    """Run on startup in dev only — in production use: alembic upgrade head."""
    # Kept for convenience during local runs without Docker; Alembic is the
    # canonical way to apply schema changes.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session
