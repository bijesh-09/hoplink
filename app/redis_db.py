import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import db_settings

logger = logging.getLogger(__name__)

# Lazily create the _client and its pool so importing the app (Alembic, tests) never opens a socket.
# Tests swap _client for a client on a throwaway DB.
_client: Redis | None = None # module/top-level variable

def get_redis() -> Redis:
    global _client # refers to the module/top-level variable of this file, else python would see _client as local var to this fn
    if _client is None:
        _client = Redis.from_url(url=db_settings.REDIS_URL, decode_responses=True) # only the the _client and its pool is created, the actual conn to redis isnt yet made, its like db engine
    return _client
        
async def check_redis_conn() -> bool:
    logger.info("Checking Redis connection...")
    try:
        pong = await get_redis().ping()
    except RedisError as exc:
        logger.error("Redis connection failed: %s", exc)
        return False

    if not pong:
        logger.warning("Redis PING returned a falsy response: %r", pong)
        return False

    logger.info("Redis connection succeeded.")
    return True

async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
