import logging, json, random, secrets, contextlib, asyncio

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from dataclasses import dataclass
from datetime import datetime, UTC
from redis.exceptions import RedisError

from app.config import db_settings
from app.redis_db import get_redis
from app.models import Link

logger = logging.getLogger(__name__) # creates or retrieves a logger named after the current module/file
                                        # so log output shows where messages come from and can be controlled per module.

NEGATIVE = "!"              # value stored for a known-missing code
LOCK_TTL_SECONDS = 5        # must exceed worst-case DB read; also the crash timeout
WAIT_TRIES = 10             # losers poll ~0.5s before falling back to Postgres
WAIT_INTERVAL = 0.05
# object() always creates new instance in memory so if _MISS was created before then _MISS is object() will be false 
_MISS = object()            # no entry at all (not even a negative one)

# @dataclass generates boilerplate methods (__init__, __repr__, __eq__, etc.) for a class 
@dataclass(frozen=True) # frozen=True makes instances immutable (read-only after creation).
class CachedLink:
    target_url: str
    status: str
    expires_at: datetime | None


def key_for(code: str) -> str:
    return f"link:{code}"


def _lock_key(code: str) -> str:
    return f"lock:link:{code}"


# redis runs the LUA script atomically, so our GET and DEL will run in single execution
#  this helps prevent interleaving of other calls into current call holding the lock
#  note the KEYS and ARGV are 1-indexed not 0-indexed
_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

async def _release_lock(code: str, token: str) -> None:
    await get_redis().eval(_RELEASE_LOCK_LUA, 1, _lock_key(code), token)


def _to_json(link: CachedLink) -> str:
    return json.dumps(
        {
            "target": link.target_url,
            "status": link.status,
            "expires_at": link.expires_at.isoformat() if link.expires_at else None
        },
        separators=(",", ":") # to strip off spaces left after "," and ":" to minimize cost
    )

def _from_json(raw: str) -> CachedLink:
    data = json.loads(raw)
    expires = data.get("expires_at")
    return CachedLink(
        target_url=data["target"],
        status=data["status"],
        expires_at=datetime.fromisoformat(expires) if expires else None
    )

def _ttl_seconds(expires_at: datetime | None) -> int:
    """TTL with jitter, never outliving the link's own expiry. 0 = don't cache."""
    
    ttl = db_settings.CACHE_TTL_SECONDS 
    
    if expires_at is not None:
        ttl = min(ttl, int( (expires_at - datetime.now(UTC)).total_seconds() )) # ttl can be negative if the expires_at is already crossed
    if ttl <= 0:
        return 0
    
    # using 1 as safeguard cuz: if 0 < ttl < 1, for eg ttl=0.92 then int(0.92) becomes 0 which is dead for redis TTL
    # adding jitter so that cached keys with the same base TTL do not expire at the exact same moment and trigger a cache stampede.
    return max(1, int(ttl * random.uniform(0.9, 1.1))) 


async def _load_from_db(session: AsyncSession, code: str) -> CachedLink | None: 
    """The only place the redirect reads Postgres. Tests patch this to count hits."""

    link = await session.scalar(
        select(Link).where(Link.code == code, Link.deleted_at.is_(None))
    )
    if link is None:
        return None # return None if the link was soft deleted from db
    return CachedLink(
        target_url=link.target_url,
        status=link.status,
        expires_at=link.expires_at,
    )


async def _get(code: str) -> CachedLink | None | object:
    """CachedLink on hit, None on a negative hit, _MISS when absent."""
    raw = await get_redis().get(key_for(code))

    if raw is None:
        return _MISS # miss if the key doesnt exist
    if raw == NEGATIVE:
        return None # if the link is soft deleted
    try:
        return _from_json(raw)
    except (KeyError, TypeError, ValueError):
        await get_redis().delete(key_for(code))
        return _MISS # deletes the key and returns miss if the key is corrupted


async def set_cached(code: str, link: CachedLink) -> None:
    ttl = _ttl_seconds(link.expires_at)
    if ttl == 0:
        return
    await get_redis().set(name=key_for(code), value=_to_json(link), ex=ttl)


# add the link to the redis cache
async def warm(link: Link) -> None:
    if not db_settings.CACHE_ENABLED:
        return
    try:
        await set_cached(
            code=link.code,
            link=CachedLink(link.target_url, link.status, link.expires_at)
        )
    except RedisError:
        logger.warning("Could not warm cache for %s", link.code, exc_info=True)


async def invalidate(code: str) -> None:
    if not db_settings.CACHE_ENABLED:
        return
    try:
        await get_redis().delete(key_for(code))
    except RedisError:
        logger.warning("Could not invalidate cache for %s", code, exc_info=True)


async def _resolve_cached(session: AsyncSession, code: str) -> CachedLink | None:

    cached = await _get(code)
    if cached is not _MISS:
        return cached # return CachedLink as it is or return None if the cache was stale

    # if cache was missed i.e. no cache in redis then load from db
    # Single-flight: one request loads Postgres, the rest wait and re-read.

    token = secrets.token_hex(8)

    # this if block only runs if the key doesnt exist in redis
    # the lock we are setting here is a convention, not a db level lock like in RDBMS
    # the lock prevents other callers who are trying to read from postgres for the same link that current
        # winner caller is trying to read from postgres
    if await get_redis().set(
        _lock_key(code), token, nx=True, ex=LOCK_TTL_SECONDS # nx=True sets the key only if it doesnt exist, else returns None
    ):
        try:
            loaded = await _load_from_db(session, code)
            if loaded is None:
                await get_redis().set( # expire the key within 60secs if it exists in redis, but its link is deleted in postgres
                    key_for(code),
                    NEGATIVE,
                    ex=db_settings.NEGATIVE_CACHE_TTL_SECONDS # setting key expiration 0 sec is err in redis, it should be +ve int
                    # NEGATIVE_CACHE_TTL_SECONDS is set to 60secs for now, if it was set to 1 sec then bots would hit postgres 60times more 
                )
                return None
            await set_cached(code, loaded) # doesnt set at all if the link already crossed its expiry date
            return loaded # return the link to api caller, cuz even if its expired we need routes to send 410 to client
        finally:
            with contextlib.suppress(RedisError):
                # only the owner caller having correct token value can release the lock once the link is loaded from postgres
                await _release_lock(code, token) 

            # the with contextlib.suppress(RedisError) is like:
            #   try: await _release_lock(code, token)
            #   except RedisError: pass 
            # NOTE: The lock key will expire in 5 ttl anyway so it wont block other callers forever

    # losers will keep on trying for 10 attempts
    for _ in range(WAIT_TRIES):
        await asyncio.sleep(WAIT_INTERVAL)
        cached = await _get(code)
        if cached is not _MISS:
            return cached

    # Lock holder is too slow or died: do the load ourselves rather than 503.
    fallback_loaded = await _load_from_db(session, code)
    if fallback_loaded is None:
        await get_redis().set( 
            key_for(code),
            NEGATIVE,
            ex=db_settings.NEGATIVE_CACHE_TTL_SECONDS 
        )
        return None
    return fallback_loaded


async def resolve_link(session: AsyncSession, code: str) -> CachedLink | None:
    """Cache-aside lookup. None = unknown/deleted. Never fails on Redis down."""
    if not db_settings.CACHE_ENABLED:
        return await _load_from_db(session, code)
    try:
        return await _resolve_cached(session, code)
    except RedisError:
        logger.warning(
            "redis unavailable; serving %s from postgres", code, exc_info=True
        )
        return await _load_from_db(session, code)