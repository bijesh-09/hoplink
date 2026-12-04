import asyncio

import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy import distinct, func, select, text

from app.models import Link

# Path only: the real host comes from AsyncClient(base_url="http://test") in
# conftest. Tests run the ASGI app in-process (ASGITransport), so there is no
# server on localhost:8000 to talk to.
BASE = "/api/v1/links"


async def test_create_returns_201(client: AsyncClient):
    res = await client.post(BASE, json={"url": "https://example.com/some/path"})
    assert res.status_code == status.HTTP_201_CREATED, res.text

    body = res.json()
    assert set(body) == {"code", "target_url", "status", "created_at", "expires_at", "short_url"}
    assert body["target_url"] == "https://example.com/some/path"
    assert body["short_url"].endswith("/" + body["code"])
    assert len(body["code"]) == 7
    assert res.headers["Location"] == f"/api/v1/links/{body['code']}"



async def test_create_then_redirect(client: AsyncClient):
    target = "https://example.com/some/path"
    res = await client.post(BASE, json={"url": target})
    assert res.status_code == status.HTTP_201_CREATED, res.text
    code = res.json()["code"]

    r = await client.get(f"/{code}", follow_redirects=False)
    assert r.status_code == status.HTTP_302_FOUND
    assert r.headers["Location"] == target
    assert r.headers["Cache-Control"] == "no-store"


async def test_redirect_unknown_code_returns_404(client: AsyncClient):
    res = await client.get("/doesnotexist", follow_redirects=False)
    assert res.status_code == status.HTTP_404_NOT_FOUND
    assert res.json()["detail"] == "Link not found"


@pytest.mark.parametrize(
    "bad_code",
    ["ab", "a" * 33, "at@sign", "dot.dot", "semi;colon", "plus+sign"],
    ids=["too-short", "too-long", "at-sign", "dot", "semicolon", "plus"],
)
async def test_redirect_malformed_code_returns_404(client: AsyncClient, bad_code: str):
    res = await client.get(f"/{bad_code}", follow_redirects=False)
    assert res.status_code == status.HTTP_404_NOT_FOUND
    assert res.json()["detail"] == "alias must be 3-32 characters of [A-Za-z0-9_-]"


@pytest.mark.parametrize("reserved", ["api", "metrics", "signup"], ids=lambda v: v)
async def test_redirect_reserved_code_returns_404(client: AsyncClient, reserved: str):
    res = await client.get(f"/{reserved}", follow_redirects=False)
    assert res.status_code == status.HTTP_404_NOT_FOUND
    assert res.json()["detail"] == "alias is reserved"


async def test_custom_alias_created_and_used(client: AsyncClient):
    res = await client.post(
        BASE,
        json={"url": "https://example.com/x", "custom_alias": "spring-sale"},
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text
    assert res.json()["code"] == "spring-sale"

    r = await client.get("/spring-sale", follow_redirects=False)
    assert r.status_code == status.HTTP_302_FOUND


async def test_duplicate_alias_returns_409(client: AsyncClient):
    body = {"url": "https://example.com/x", "custom_alias": "taken-alias"}
    first = await client.post(BASE, json=body)
    assert first.status_code == status.HTTP_201_CREATED, first.text

    second = await client.post(BASE, json=body)
    assert second.status_code == status.HTTP_409_CONFLICT
    assert second.json()["detail"] == "alias already taken"


@pytest.mark.parametrize(
    "custom_alias",
    [
        "has space",
        "semi;colon",
        "at@sign",
        "dot.dot",
        "plus+sign",
        "emoji😀",
        "ab",          # too short
        "a" * 33,      # too long
        "api",         # reserved
    ],
    ids=[
        "space",
        "semicolon",
        "at-sign",
        "dot",
        "plus",
        "emoji",
        "too-short",
        "too-long",
        "reserved",
    ],
)
async def test_on_create_link_invalid_or_reserved_alias_returns_422(
    client: AsyncClient, custom_alias: str
):
    res = await client.post(
        BASE, json={"url": "https://example.com/x", "custom_alias": custom_alias}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, res.text


@pytest.mark.parametrize(
    ("sql", "detail"),
    [
        ("UPDATE links SET status = 'disabled' WHERE code = :c", "Link is disabled"),
        (
            "UPDATE links SET expires_at = now() - interval '1 hour' WHERE code = :c",
            "Link has expired",
        ),
    ],
    ids=["disabled", "expired"],
)
async def test_inactive_link_returns_410(
    client: AsyncClient,
    session_factory,
    sql: str,
    detail: str,
):
    # the API rejects a past expires_at, so create a valid link then mutate the DB
    res = await client.post(BASE, json={"url": "https://example.com/x"})
    assert res.status_code == status.HTTP_201_CREATED, res.text
    code = res.json()["code"]

    async with session_factory() as session:
        await session.execute(text(sql), {"c": code})
        await session.commit()

    r = await client.get(f"/{code}", follow_redirects=False)
    assert r.status_code == status.HTTP_410_GONE
    assert r.json()["detail"] == detail


async def test_1000_concurrent_creates_have_no_duplicate_codes(
    client: AsyncClient,
    session_factory,
):
    N = 1000

    async def create_one(i: int):
        return await client.post(BASE, json={"url": f"https://example.com/r/{i}"})

    responses = await asyncio.gather(*(create_one(i) for i in range(N)))

    # A failing response is (status_code, body); keep both so the assertion
    # message is actually useful.
    failures = [
        {"status": r.status_code, "body": r.text}
        for r in responses
        if r.status_code != status.HTTP_201_CREATED
    ]
    assert not failures, f"{len(failures)} failures, first 5: {failures[:5]}"

    codes = [r.json()["code"] for r in responses]
    assert len(codes) == N
    assert len(set(codes)) == N, "duplicate codes returned by create"

    # checking against the DB: N rows, N distinct codes
    async with session_factory() as session:
        total = await session.scalar(select(func.count()).select_from(Link))
        distinct_total = await session.scalar(select(func.count(distinct(Link.code))))
    assert total == N
    assert distinct_total == N


async def test_two_concurrent_same_alias_one_201_one_409(client: AsyncClient):
    async def create_one():
        return await client.post(
            BASE,
            json={"url": "https://example.com", "custom_alias": "race-alias"},
        )

    r1, r2 = await asyncio.gather(create_one(), create_one())
    assert sorted([r1.status_code, r2.status_code]) == [
        status.HTTP_201_CREATED,
        status.HTTP_409_CONFLICT,
    ]
