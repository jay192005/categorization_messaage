"""
database.py
-----------
SQLAlchemy async engine and session factory.
All other modules import `engine`, `Base`, and `get_db` from here.
"""

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

# ---------------------------------------------------------
# DATABASE URL
# Format: mysql+aiomysql://user:password@host:port/database
#
# TO CONFIGURE: Create a .env file in the project root with:
#   DB_USER=root
#   DB_PASSWORD=your_password
#   DB_HOST=localhost
#   DB_PORT=3306
#   DB_NAME=whatsapp_notices
#
# Then run this SQL once to create the DB:
#   CREATE DATABASE IF NOT EXISTS whatsapp_notices CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
# ---------------------------------------------------------

import os
from urllib.parse import quote_plus
from dotenv import load_dotenv

load_dotenv()

DB_USER     = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "password")
DB_HOST     = os.getenv("DB_HOST", "localhost")
DB_PORT     = os.getenv("DB_PORT", "3306")
DB_NAME     = os.getenv("DB_NAME", "whatsapp_notices")

# quote_plus encodes special characters in the password (e.g. @ → %40, # → %23)
# This prevents the URL parser from misreading the host/database fields.
_encoded_password = quote_plus(DB_PASSWORD)

DATABASE_URL = f"mysql+aiomysql://{DB_USER}:{_encoded_password}@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset=utf8mb4"

# Async engine
# NOTE: pool_pre_ping=True is intentionally removed — it is incompatible with
# aiomysql's async connection (.ping() requires a 'reconnect' arg in sync mode).
# pool_recycle=3600 handles stale connections safely without needing pre-ping.
engine = create_async_engine(
    DATABASE_URL,
    echo=False,          # Set True to log raw SQL for debugging
    pool_recycle=3600,
    pool_pre_ping=False,
)

# Session factory: expire_on_commit=False keeps objects usable after commit
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Shared declarative base — all ORM models inherit from this."""
    pass


async def get_db():
    """
    FastAPI dependency that yields a DB session and guarantees cleanup.
    Usage: db: AsyncSession = Depends(get_db)
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
