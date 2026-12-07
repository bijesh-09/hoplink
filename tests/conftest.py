from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from redis.asyncio import Redis
import app.redis_db as redis_module

from alembic import command
from app.config import db_settings
from app.database import get_async_db
from app.main import app
from app.models import Base

# NOTE on scopes vs event loops (two different axes):
#   scope="..."      -> fixture LIFETIME. How long the instance is cached
#                       (session = built once, reused by every test).
#                       Defaults to "function" and is NOT changed by pyproject.
#   loop_scope="..." -> WHICH EVENT LOOP the async fixture/test coroutine runs on.
#
#   pyproject.toml sets:
#       asyncio_default_fixture_loop_scope = "session"   # loop_scope only
#       asyncio_default_test_loop_scope    = "session"   # loop_scope only
#   so every async fixture AND test shares ONE loop. That is required because the
#   engine below is session-scoped: a pooled asyncpg connection is bound to the
#   loop that created it, and reusing it from another loop raises
#   "attached to a different loop".
#
#   The pyproject options do NOT make fixtures session-scoped. Lifetime is still
#   declared with scope=... on each fixture:
#       engine / session_factory -> scope="session"  (explicit, on purpose)
#       clean_db / client        -> scope="function" (explicit, though it's the default)

# using psycopg for alembic (sync), asyncpg for the app (async)
SYNC_TEST_URL = URL.create(
    "postgresql+psycopg",
    username=db_settings.database_username,
    password=db_settings.database_password,
    host=db_settings.database_hostname,
    database=db_settings.test_database_name,
)

ASYNC_TEST_URL = URL.create(
    "postgresql+asyncpg",
    username=db_settings.database_username,
    password=db_settings.database_password,
    host=db_settings.database_hostname,
    database=db_settings.test_database_name,
)


# Alembic is blocking/sync, so this stays a plain (sync) fixture.
# scope="session": the session-scoped `engine` depends on it, so this must also be
# session-scoped (a session fixture cannot depend on a function one: ScopeMismatch).
# It also makes migrations run once per pytest run instead of per test.
@pytest.fixture(scope="session")
def migrated_db():
    alembic_cfg = Config("alembic.ini")
    # alembic/env.py reads this instead of the real DB URL
    alembic_cfg.attributes["test_url"] = SYNC_TEST_URL
    command.downgrade(alembic_cfg, "base")  # reset test DB on every run
    command.upgrade(alembic_cfg, "head")


@pytest_asyncio.fixture(scope="session")
async def engine(migrated_db) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(
        ASYNC_TEST_URL,
        pool_size=20,        # idle connections kept
        max_overflow=20,     # extra connections beyond pool_size
        pool_timeout=30,     # seconds to wait for a free connection
        pool_pre_ping=True,  # detect dead connections
        pool_recycle=1800,   # recycle connections after 30 min
    )
    async with eng.begin() as conn:
        await conn.execute(text("SELECT 1"))
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture(scope="session")
async def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


@pytest_asyncio.fixture
async def clean_db(session_factory: async_sessionmaker[AsyncSession]):
    """Truncate every table after each test so tests stay independent.

    Runs *after* the test (yield first). TRUNCATE ... RESTART IDENTITY CASCADE
    clears all FK-linked tables in one statement and resets BIGINT counters,
    which keeps generated ids deterministic across tests.
    """
    yield

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with session_factory() as session:
        await session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await session.commit()


# Point the app's get_async_db dependency at the test database.
# pop() (not clear()) so we don't wipe unrelated overrides.
@pytest_asyncio.fixture(scope="session", autouse=True)
async def override_db(session_factory: async_sessionmaker[AsyncSession]):
    async def get_test_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_async_db] = get_test_db
    yield
    app.dependency_overrides.pop(get_async_db, None)


# Function-scoped client -> each test gets a fresh client, but still on the
# session loop. ASGITransport runs the app in-process (no sockets, no server)
# and does NOT emit lifespan events, so check_db_conn() won't run here.
@pytest_asyncio.fixture
async def client(
    clean_db,
    override_db,
) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        yield client


# register and login both
@pytest_asyncio.fixture
async def make_user(client: AsyncClient):
    """Register + log in, returning the Authorization header for that user."""

    async def _make(
        username: str = "alice", password: str = "password123"
    ) -> dict[str, str]:
        res = await client.post(
            "/api/v1/auth/register",
            json={"username": username, "password": password},
        )
        assert res.status_code == 201, res.text

        res = await client.post(
            "/api/v1/auth/login",
            data={"username": username, "password": password},
        )
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    return _make


# Redis is only touched by cache tests; everything else runs with the cache off,
# so the existing Postgres-only tests need no Redis server.
@pytest.fixture(autouse=True)
def cache_disabled_by_default():
    old = db_settings.CACHE_ENABLED
    db_settings.CACHE_ENABLED = False
    yield
    db_settings.CACHE_ENABLED = old


# Assumes REDIS_URL ends in "/<db>", e.g. redis://localhost:6379/0.
TEST_REDIS_URL = db_settings.REDIS_URL.rsplit("/", 1)[0] + "/15"


@pytest_asyncio.fixture
async def redis_client():
    """A real Redis on DB 15, flushed around every test that asks for it."""
    client = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    await client.flushdb()

    old = redis_module._client
    redis_module._client = client
    try:
        yield client
    finally:
        redis_module._client = old
        await client.flushdb()
        await client.aclose()


@pytest_asyncio.fixture
async def cache_on(redis_client):
    old = db_settings.CACHE_ENABLED
    db_settings.CACHE_ENABLED = True
    yield redis_client
    db_settings.CACHE_ENABLED = old