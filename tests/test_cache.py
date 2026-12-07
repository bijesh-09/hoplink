import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import status
from httpx import AsyncClient
from redis.asyncio import Redis

from app.config import db_settings
from app.services import cache

BASE = "/api/v1/links"


async def _create(
    client: AsyncClient, headers: dict | None = None, **body
) -> str:
    res = await client.post(
        BASE,
        json={"url": "https://example.com/x", **body},
        headers=headers or {},
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text
    return res.json()["code"]

# pytest's built-in monkeypatch fixture dynamically swaps an attribute on an object for the duration of a 
#   single test, then auto restores the original attribute when the test ends.
@pytest.fixture
def db_loads(monkeypatch):
    """Count calls to the one function that reads links from Postgres."""
    calls = 0
    real = cache._load_from_db # now real references to the original fn location

    async def counted(session, code):
        nonlocal calls # nonlocal variable means the var exists in outer enclosing func(not global), instead of the var being local to current fn
        calls += 1
        return await real(session, code)
        # here, await _load_from_db(session, code) would cause infinite recursion cuz its currently replaced by counted

    monkeypatch.setattr(cache, "_load_from_db", counted)
    return lambda: calls # returning fn instead of calls var directly cuz we could check updated calls count after running requests


# --- happy path -----------------------------------------------------------


async def test_create_warms_the_cache(client, cache_on, db_loads):
    code = await _create(client)
    assert db_loads() == 0

    res = await client.get(f"/{code}", follow_redirects=False)
    assert res.status_code == status.HTTP_302_FOUND
    assert db_loads() == 0  # warm() ran on create, so the first redirect is a hit


async def test_second_redirect_is_served_from_cache(client, cache_on, db_loads):
    code = await _create(client)
    await cache.invalidate(code)  # force a cold read

    first = await client.get(f"/{code}", follow_redirects=False)
    assert first.status_code == status.HTTP_302_FOUND
    assert first.headers["Cache-Control"] == "no-store"
    assert db_loads() == 1

    second = await client.get(f"/{code}", follow_redirects=False)
    assert second.status_code == status.HTTP_302_FOUND
    assert second.headers["Location"] == first.headers["Location"]
    assert db_loads() == 1  # served from Redis


# --- validation and negative cases (regression: 404, never 500) -----------


async def test_unknown_code_is_negatively_cached_404_not_500(
    client, cache_on, db_loads
):
    first = await client.get("/doesnotexist", follow_redirects=False)
    assert first.status_code == status.HTTP_404_NOT_FOUND
    assert first.json()["detail"] == "Link not found"
    assert db_loads() == 1

    marker = await cache_on.get(cache.key_for("doesnotexist"))
    assert marker == cache.NEGATIVE
    ttl = await cache_on.ttl(cache.key_for("doesnotexist"))
    assert 0 < ttl <= db_settings.NEGATIVE_CACHE_TTL_SECONDS

    second = await client.get("/doesnotexist", follow_redirects=False)
    assert second.status_code == status.HTTP_404_NOT_FOUND
    assert db_loads() == 1  # the raw "!" must not be parsed as JSON


@pytest.mark.parametrize("bad", ["ab", "api"], ids=["too-short", "reserved"])
async def test_malformed_or_reserved_code_skips_db_and_cache(
    client, cache_on, db_loads, bad
):
    res = await client.get(f"/{bad}", follow_redirects=False)
    assert res.status_code == status.HTTP_404_NOT_FOUND
    assert db_loads() == 0
    assert await cache_on.dbsize() == 0


# --- authorization --------------------------------------------------------


async def test_non_owner_patch_does_not_touch_the_cache(
    client, cache_on, make_user
):
    alice = await make_user("alice")
    bob = await make_user("bob")
    code = await _create(client, headers=alice)
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).headers["Location"] == "https://example.com/x"

    res = await client.patch(
        f"{BASE}/{code}",
        headers=bob,
        json={"url": "https://evil.example"},
    )
    assert res.status_code == status.HTTP_403_FORBIDDEN

    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).headers["Location"] == "https://example.com/x"


# --- state and business rules --------------------------------------------


async def test_patch_url_invalidates_the_cached_target(
    client, cache_on, make_user
):
    headers = await make_user()
    code = await _create(client, headers=headers)

    assert await cache_on.exists(cache.key_for(code)) == 1

    first = await client.get(f"/{code}", follow_redirects=False)
    assert first.headers["Location"] == "https://example.com/x"

    res = await client.patch(
        f"{BASE}/{code}",
        headers=headers,
        json={"url": "https://example.com/new"},
    )
    assert res.status_code == status.HTTP_200_OK, res.text

    assert await cache_on.exists(cache.key_for(code)) == 0

    second = await client.get(f"/{code}", follow_redirects=False)
    assert second.headers["Location"] == "https://example.com/new"


async def test_disable_is_visible_immediately(client, cache_on, make_user):
    headers = await make_user()
    code = await _create(client, headers=headers)
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_302_FOUND

    await client.patch(
        f"{BASE}/{code}", headers=headers, json={"status": "disabled"}
    )
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_410_GONE


async def test_delete_invalidates_the_cache(client, cache_on, make_user):
    headers = await make_user()
    code = await _create(client, headers=headers)
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_302_FOUND

    assert (
        await client.delete(f"{BASE}/{code}", headers=headers)
    ).status_code == status.HTTP_204_NO_CONTENT
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_404_NOT_FOUND


async def test_expired_entry_in_cache_returns_410(client, cache_on):
    code = await _create(client)

    expired = cache.CachedLink(
        target_url="https://example.com/x",
        status="active",
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    await cache_on.set(cache.key_for(code), cache._to_json(expired), ex=60)

    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_410_GONE


# --- concurrency ----------------------------------------------------------


async def test_lock_release_only_deletes_its_own_token(cache_on):
    code = "lock-test"
    key = cache._lock_key(code)

    await cache_on.set(key, "someone-else")
    await cache._release_lock(code, "my-token")
    assert await cache_on.get(key) == "someone-else"

    await cache_on.set(key, "my-token")
    await cache._release_lock(code, "my-token")
    assert await cache_on.get(key) is None


async def test_concurrent_cold_misses_load_postgres_once(
    client, cache_on, db_loads, monkeypatch
):
    code = await _create(client)
    await cache.invalidate(code)
    # Give the winner time to finish; losers return as soon as the key lands.
    monkeypatch.setattr(cache, "WAIT_INTERVAL", 0.2)

    responses = await asyncio.gather(
        *(client.get(f"/{code}", follow_redirects=False) for _ in range(5))
    )
    assert {r.status_code for r in responses} == {status.HTTP_302_FOUND}
    assert db_loads() == 1


# --- data integrity -------------------------------------------------------


async def test_corrupt_cache_entry_is_healed_from_postgres(client, cache_on):
    code = await _create(client)
    await cache_on.set(cache.key_for(code), "not-json", ex=60)

    res = await client.get(f"/{code}", follow_redirects=False)
    assert res.status_code == status.HTTP_302_FOUND

    healed = await cache_on.get(cache.key_for(code))
    assert cache._from_json(healed) == cache.CachedLink(
        target_url="https://example.com/x",
        status="active",
        expires_at=None,
    )


def test_cache_value_roundtrip_and_ttl_bounds():
    original = cache.CachedLink(
        target_url="https://example.com/x",
        status="active",
        expires_at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert cache._from_json(cache._to_json(original)) == original

    soon = datetime.now(UTC) + timedelta(seconds=10)
    assert 0 < cache._ttl_seconds(soon) <= 11
    assert cache._ttl_seconds(datetime.now(UTC) - timedelta(seconds=1)) == 0


# --- failure behavior -----------------------------------------------------


async def test_redirect_survives_redis_outage(client, cache_on, monkeypatch):
    code = await _create(client)

    dead = Redis.from_url(
        "redis://127.0.0.1:1/0",
        decode_responses=True,
        socket_connect_timeout=0.01,
    )
    monkeypatch.setattr(cache, "get_redis", lambda: dead)
    try:
        res = await client.get(f"/{code}", follow_redirects=False)
        assert res.status_code == status.HTTP_302_FOUND
    finally:
        await dead.aclose()


async def test_invalidation_failure_does_not_break_a_patch(
    client, cache_on, make_user, monkeypatch
):
    headers = await make_user()
    code = await _create(client, headers=headers)

    dead = Redis.from_url(
        "redis://127.0.0.1:1/0",
        decode_responses=True,
        socket_connect_timeout=0.01,
    )
    monkeypatch.setattr(cache, "get_redis", lambda: dead)
    try:
        res = await client.patch(
            f"{BASE}/{code}",
            headers=headers,
            json={"url": "https://example.com/new"},
        )
        assert res.status_code == status.HTTP_200_OK, res.text
        assert res.json()["target_url"] == "https://example.com/new"
    finally:
        await dead.aclose()
