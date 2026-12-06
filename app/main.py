import logging
import os

# for handling exceptions globally with grace
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

from redis.exceptions import RedisError
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.database import check_db_conn, engine
from app.redis_db import check_redis_conn, close_redis

from app.routers import links, redirect, auth


async def lifespan(app: FastAPI):
     # Runs once when this server process starts
    db_ok = await check_db_conn()
    if not db_ok:
        raise RuntimeError("Database connection failed during startup")

    #  Redis is optional at boot: if it is down, redirects fall back to Postgres.
    redis_ok = await check_redis_conn()
    if not redis_ok:
        logger.warning("Redis unreachable at startup; redirects will use postgres")


    yield  # FastAPI serves requests while paused here

    # Runs once when this server process shuts down
    await close_redis()
    await engine.dispose()

logger = logging.getLogger(__name__)
app = FastAPI(lifespan=lifespan)

origins = []

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
async def root():
    return {"message": "Hello World"}

@app.get("/health")
async def health():
    return {"status": "ok"}

# global last resort exception handler
# Dont blanket "except Exception" in the route cuz it hides bugs
@app.exception_handler(Exception)
async def unhandled_exc_handler(request: Request, exc):
    logger.error(
      "Unhandled exception on %s %s (%s)",
      request.method,
      request.url.path,
      type(exc).__name__,
      exc_info=exc,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error"},
    )

app.include_router(links.router)
app.include_router(redirect.router)
app.include_router(auth.router)
