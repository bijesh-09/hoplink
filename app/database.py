import logging
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import db_settings

logger = logging.getLogger(__name__)

# using psycopg for alembic, while asyncpg for lifetime db conn, and testdb
SQLALCHEMY_DATABASE_URL = URL.create(
    "postgresql+asyncpg",
    username=db_settings.database_username,
    password=db_settings.database_password,
    host=db_settings.database_hostname,
    database=db_settings.database_name
)


engine = create_async_engine(
    SQLALCHEMY_DATABASE_URL,
    # Neon suspends its compute after a few minutes idle and drops the
    # connections. Without a pre-ping, the first request after Render wakes
    # can grab a dead connection and return 500. This checks it first.
    pool_pre_ping=True,
)
async_session = async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


# Test actual network connection and authentication to PostgreSQL
async def check_db_conn() -> bool:
    logger.info("Checking database connection...")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.error("Database connection failed: %s", exc)
        return False

    logger.info("Database connection succeeded.")
    return True


async def get_async_db():
    async with async_session() as session:
        yield session   